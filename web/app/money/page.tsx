// Thallo - Copyright (C) 2026 Sai Prathyaksh Kanagat. Licensed under AGPL-3.0-or-later. See LICENSE.
"use client";

import { type FormEvent, type ReactNode, useState } from "react";

import { Empty, Failure, Loading } from "@/components/States";
import { ApiError, getSession, post } from "@/lib/api";
import { useLoad } from "@/lib/useLoad";

import styles from "./money.module.css";
import { money, PLATFORMS, RULES, ROLES, STATES, type Change, type Money, type Proposal } from "./words";

type Act = (path: string, body: unknown, done: string) => Promise<boolean>;

const text = (f: FormEvent<HTMLFormElement>, k: string) => String(new FormData(f.currentTarget).get(k) ?? "").trim();

function Field({ id, label, children }: { id: string; label: string; children: ReactNode }) {
  return (
    <div className={styles.field}>
      <label htmlFor={id}>{label}</label>
      {children}
    </div>
  );
}

function ChangeCard({ change, name, currency, canSign, act }: { change: Change; name: string; currency: string; canSign: boolean; act: Act }) {
  const needsId = change.kind === "create_paused" || change.kind === "create_ad";
  const needsValue = change.kind === "apply_signed";
  const submit = (e: FormEvent<HTMLFormElement>) => {
    e.preventDefault();
    const value = text(e, "value");
    const body = needsValue ? { live_daily: value } : needsId && value ? { external_id: value } : {};
    void act(`/changes/${change.id}/confirm`, body, "Checklist recorded.");
  };
  return (
    <li className={styles.item}>
      <div className={styles.head}>
        <span className={styles.name}>{name}</span>
        <span className={change.kind === "pause" ? "chip blocked" : "chip flag"}>Waiting on a person</span>
      </div>
      <p className={styles.text}>{change.reason}</p>
      <ol className={styles.steps}>{change.steps.map((s) => <li key={s}>{s}</li>)}</ol>
      {change.note ? <p className={styles.quiet}>Connection: {change.note}.</p> : null}
      {canSign ? (
        <form className={styles.form} onSubmit={submit}>
          {needsId || needsValue ? (
            <Field id={`v-${change.id}`} label={needsValue ? `Live daily budget you see, in ${currency}` : "Id from the ad platform, if not added yet"}>
              <input id={`v-${change.id}`} name="value" inputMode={needsValue ? "decimal" : "text"} required={needsValue}
                     pattern={needsValue ? "[0-9]+([.][0-9]{1,2})?" : undefined} maxLength={64} autoComplete="off" />
            </Field>
          ) : null}
          <div className="row"><button className="button primary">{change.kind === "pause" ? "I paused it" : "I did exactly this"}</button></div>
        </form>
      ) : <p className={styles.quiet}>A founder, approver or operator confirms this.</p>}
    </li>
  );
}

function ProposalCard({ p, name, currency, canSign, busy, act }: { p: Proposal; name: string; currency: string; canSign: boolean; busy: boolean; act: Act }) {
  return (
    <li className={styles.item}>
      <div className={styles.head}>
        <span className={styles.name}>{name}</span>
        <span className={p.state === "apply_failed" ? "chip blocked" : "chip info"}>{STATES[p.state] ?? p.state}</span>
      </div>
      <p className={styles.move}>{money(p.from_daily, currency)} to {money(p.to_daily, currency)} a day</p>
      <p className={styles.text}>{p.reason}</p>
      <p className={styles.quiet}>{RULES[p.rule] ?? p.rule}. Evidence: {p.window}.</p>
      {p.ad_id ? <p className={styles.quiet}>Also switches on one ad.</p> : null}
      {canSign ? (
        <div className="row">
          {p.state === "proposed" ? (
            <button className="button primary" onClick={() => act(`/proposals/${p.id}/sign`, { shown_sha256: p.sha256 }, "Signed. Nothing has changed on the platform yet.")}>
              Sign {money(p.to_daily, currency)} a day
            </button>
          ) : null}
          {(p.state === "signed" || p.state === "apply_failed") && !busy ? (
            <button className="button primary" onClick={() => act(`/proposals/${p.id}/apply`, undefined, "Started. Follow the checklist.")}>Apply the signed change</button>
          ) : null}
          {p.state !== "applied" && !busy ? (
            <button className="button quiet" onClick={() => act(`/proposals/${p.id}/decline`, undefined, "Turned down.")}>
              {p.state === "proposed" ? "Decline" : "Withdraw signature"}
            </button>
          ) : null}
        </div>
      ) : <p className={styles.quiet}>A founder, approver or operator signs this.</p>}
    </li>
  );
}

function Outcomes({ act }: { act: Act }) {
  const [platform, setPlatform] = useState("meta");
  const [load, reload] = useLoad<{
    policy_allows: boolean; sha256: string; total: number; counts: Record<string, number>;
    people: { person_id: string; name: string; consent_id: string | null }[];
  }>(`/api/ads/outcomes/${platform}`);
  const [note, setNote] = useState<string | null>(null);
  const send = async (sha: string) => {
    try {
      const r = await post<{ status: string; total: number; csv: string | null }>(`/api/ads/outcomes/${platform}`, { shown_sha256: sha });
      if (r.csv) {
        const url = URL.createObjectURL(new Blob([r.csv], { type: "text/csv" }));
        const a = document.createElement("a");
        a.href = url;
        a.download = "outcomes-hashed.csv";
        a.click();
        URL.revokeObjectURL(url);
      }
      setNote(r.status === "sent" ? `${r.total} outcomes were accepted.` : r.status === "manual"
        ? "No live connection. A hashed file was downloaded for you to upload on the platform."
        : "The connection failed. Check the platform; these will not be sent again by themselves.");
    } catch (e) {
      setNote(e instanceof ApiError ? e.message : "That did not work. Try again.");
    }
    reload();
  };
  const ready = load.state === "ready" ? load.data : null;
  const consent = async (path: string, body: unknown, done: string) => {
    if (await act(path, body, done)) reload();
  };
  return (
    <>
      <div className={styles.form}>
        <Field id="o-platform" label="Platform">
          <select id="o-platform" value={platform} onChange={(e) => { setPlatform(e.target.value); setNote(null); }}>
            {Object.entries(PLATFORMS).map(([k, v]) => <option key={k} value={k}>{v}</option>)}
          </select>
        </Field>
      </div>
      {load.state === "loading" ? <p className={styles.quiet} role="status">Loading outcomes</p> : null}
      {load.state === "error" ? <Failure error={load.error} onRetry={reload} /> : null}
      {note ? <p className={styles.text} role="status">{note}</p> : null}
      {ready && !ready.policy_allows ? (
        <p className={styles.text}>Uploads are off. The region policy does not allow sharing outcomes with ad platforms. Your adviser decides that.</p>
      ) : null}
      {ready && ready.people.length === 0 ? <p className={styles.text}>Nobody has come from a {PLATFORMS[platform]} ad yet.</p> : null}
      {ready && ready.people.length > 0 ? (
        <ul className={styles.list}>
          {ready.people.map((p) => (
            <li key={p.person_id} className={styles.item}>
              <div className={styles.head}>
                <span className={styles.name}>{p.name}</span>
                <span className={p.consent_id ? "chip ready" : "chip"}>{p.consent_id ? "Said yes to sharing" : "No yes on file"}</span>
              </div>
              {p.consent_id ? (
                <div className="row"><button className="button quiet" onClick={() => consent(`/consents/${p.consent_id}/withdraw`, undefined, "Withdrawn.")}>Record a withdrawal</button></div>
              ) : (
                <form className={styles.form} onSubmit={(e) => { e.preventDefault(); void consent("/consents", { person_id: p.person_id, evidence: text(e, "evidence") }, "Recorded."); }}>
                  <Field id={`e-${p.person_id}`} label="How and when they agreed to share with ad platforms">
                    <input id={`e-${p.person_id}`} name="evidence" required maxLength={300} />
                  </Field>
                  <div className="row"><button className="button">Record their yes</button></div>
                </form>
              )}
            </li>
          ))}
        </ul>
      ) : null}
      {ready && ready.total > 0 ? (
        <>
          <p className={styles.text}>
            Ready: {ready.counts.qualified} qualified, {ready.counts.booked} booked, {ready.counts.won} won. Contact details leave only as hashes.
          </p>
          <div className="row"><button className="button primary" onClick={() => void send(ready.sha256)}>Send {ready.total} outcomes to {PLATFORMS[platform]}</button></div>
        </>
      ) : null}
    </>
  );
}

export default function MoneyPage() {
  const [load, reload] = useLoad<Money>("/api/ads");
  const [note, setNote] = useState<{ text: string; bad: boolean } | null>(null);
  if (load.state === "loading") return <Loading what="spend and budgets" />;
  if (load.state === "error") return <Failure error={load.error} onRetry={reload} />;
  const d = load.data;
  const act: Act = async (path, body, done) => {
    try {
      await post(`/api/ads${path}`, body);
      setNote({ text: done, bad: false });
      reload();
      return true;
    } catch (e) {
      setNote({ text: e instanceof ApiError ? e.message : "That did not work. Try again.", bad: true });
      return false;
    }
  };
  const upload = async (e: FormEvent<HTMLFormElement>) => {
    e.preventDefault();
    const form = new FormData(e.currentTarget);
    const file = form.get("file");
    if (!(file instanceof File)) return;
    if (file.size > 1024 * 1024) return setNote({ text: "The file is over 1 MB.", bad: true });
    try {
      const s = await getSession();
      const r = await fetch(`/api/ads/spend/${String(form.get("platform"))}`, {
        method: "POST", credentials: "same-origin", body: file,
        headers: { "content-type": "text/csv", "x-csrf-token": s.csrf_token ?? "" },
      });
      const out = (await r.json()) as { message?: string; added?: number; corrected?: number; paused?: number };
      if (!r.ok) return setNote({ text: `Nothing was imported: ${out.message ?? "the file was refused"}.`, bad: true });
      setNote({ text: `${out.added} days added, ${out.corrected} corrected.${out.paused ? ` ${out.paused} campaigns need pausing now.` : ""}`, bad: Boolean(out.paused) });
      reload();
    } catch {
      setNote({ text: "You may be offline. Nothing was imported.", bad: true });
    }
  };
  const names = Object.fromEntries(d.campaigns.map((x) => [x.id, x.name]));
  const busy = new Set(d.changes.map((x) => x.campaign_id));
  const open = d.proposals.filter((p) => ["proposed", "signed", "applied", "apply_failed"].includes(p.state));
  return (
    <section>
      <h1 className="page-title">Money</h1>
      <p className="page-sub">
        {d.allowable ? `One booked conversation may cost up to ${money(d.allowable, d.currency)}, from your growth model.`
          : "No allowable cost yet. Fill in the growth model and the stopping rule starts working."}
      </p>
      {note ? <p className={note.bad ? `${styles.status} ${styles.bad}` : styles.status} role={note.bad ? "alert" : "status"}>{note.text}</p> : null}
      {d.campaigns.length === 0 ? (
        <Empty title="No campaigns yet"><p>Add one below. It stays paused until a person signs a budget.</p></Empty>
      ) : null}
      {d.changes.length > 0 ? (
        <div className={styles.section}>
          <h2>Do this on the platform</h2>
          <ul className={styles.list}>
            {d.changes.map((x) => <ChangeCard key={x.id} change={x} name={names[x.campaign_id] ?? "Campaign"} currency={d.currency} canSign={d.can_sign} act={act} />)}
          </ul>
        </div>
      ) : null}
      {open.length > 0 ? (
        <div className={styles.section}>
          <h2>Budget changes to decide</h2>
          <ul className={styles.list}>
            {open.map((p) => <ProposalCard key={p.id} p={p} name={names[p.campaign_id] ?? "Campaign"} currency={d.currency} canSign={d.can_sign} busy={busy.has(p.campaign_id)} act={act} />)}
          </ul>
        </div>
      ) : null}
      {d.campaigns.length > 0 ? (
        <div className={styles.section}>
          <h2>Campaigns</h2>
          <div className={styles.wrap}>
            <table className={styles.table}>
              <thead><tr><th scope="col">Campaign</th><th scope="col">State</th><th scope="col">Daily</th><th scope="col">Spent</th><th scope="col">Booked</th><th scope="col">Per booking</th></tr></thead>
              <tbody>
                {d.campaigns.map((x) => (
                  <tr key={x.id}>
                    <th scope="row">{x.name}<br /><span className={styles.quiet}>{PLATFORMS[x.platform] ?? x.platform}, {ROLES[x.role] ?? x.role}</span></th>
                    <td><span className={x.state === "active" ? "chip ready" : "chip"}>{STATES[x.state] ?? x.state}</span></td>
                    <td className={styles.num}>{x.daily_budget ? money(x.daily_budget, d.currency) : "None signed"}</td>
                    <td className={styles.num}>{x.spend_total ? `${money(x.spend_total, d.currency)} over ${x.days} days` : "No data"}</td>
                    <td className={styles.num}>{x.booked} of {x.tracked_visits} tracked visits</td>
                    <td className={styles.num}>{x.cost_per_booking ? money(x.cost_per_booking, d.currency) : "None yet"}{x.target_cost ? <><br /><span className={styles.quiet}>target {money(x.target_cost, d.currency)}</span></> : null}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          {d.allowable ? <p className={styles.quiet}>Targets are starting defaults from the plan, not benchmarks.</p> : null}
          {d.can_sign ? (
            <details>
              <summary>Pause a campaign</summary>
              <form className={styles.form} onSubmit={(e) => { e.preventDefault(); void act(`/campaigns/${text(e, "campaign")}/pause`, { reason: text(e, "reason") }, "Pause started."); }}>
                <Field id="s-campaign" label="Campaign"><select id="s-campaign" name="campaign">{d.campaigns.map((x) => <option key={x.id} value={x.id}>{x.name}</option>)}</select></Field>
                <Field id="s-reason" label="Reason"><input id="s-reason" name="reason" required maxLength={120} /></Field>
                <div className="row"><button className="button danger">Pause now</button></div>
              </form>
            </details>
          ) : null}
        </div>
      ) : null}
      {d.campaigns.length > 0 && d.can_edit ? (
        <div className={styles.section}>
          <h2>Import spend</h2>
          <p className={styles.quiet}>Columns: date, campaign_id, currency, spend, and if known impressions, clicks. One bad row refuses the whole file.{d.last_import ? ` Last import ${new Date(d.last_import).toLocaleDateString()}.` : ""}</p>
          <form className={styles.form} onSubmit={(e) => void upload(e)}>
            <Field id="i-platform" label="Platform"><select id="i-platform" name="platform">{Object.entries(PLATFORMS).map(([k, v]) => <option key={k} value={k}>{v}</option>)}</select></Field>
            <Field id="i-file" label="CSV file, up to 1 MB"><input id="i-file" name="file" type="file" accept=".csv,text/csv" required /></Field>
            <div className="row">
              <button className="button">Import spend</button>
              <a className="button quiet" href="/api/ads/spend.csv" download>Download spend</a>
            </div>
          </form>
        </div>
      ) : null}
      {d.campaigns.length > 0 && d.can_edit ? (
        <div className={styles.section}>
          <h2>Propose a budget</h2>
          <form className={styles.form} onSubmit={(e) => { e.preventDefault(); void act(`/campaigns/${text(e, "campaign")}/proposals`, { to_daily: text(e, "to"), reason: text(e, "reason"), ad_id: text(e, "ad") || null }, "Proposed. It waits for a signature."); }}>
            <Field id="p-campaign" label="Campaign"><select id="p-campaign" name="campaign">{d.campaigns.map((x) => <option key={x.id} value={x.id}>{x.name}</option>)}</select></Field>
            <Field id="p-to" label={`New daily budget in ${d.currency}, 0 to pause`}><input id="p-to" name="to" inputMode="decimal" pattern="[0-9]+([.][0-9]{1,2})?" required /></Field>
            <Field id="p-ad" label="Ad to switch on with it, optional">
              <select id="p-ad" name="ad">
                <option value="">None</option>
                {d.campaigns.flatMap((x) => x.ads.filter((a) => a.state !== "active" && a.external_id).map((a) => <option key={a.id} value={a.id}>{x.name}: {a.external_id}</option>))}
              </select>
            </Field>
            <Field id="p-why" label="Why"><input id="p-why" name="reason" required maxLength={300} /></Field>
            <div className="row"><button className="button">Propose for signing</button></div>
          </form>
        </div>
      ) : null}
      {d.can_sign ? (
        <div className={styles.section}>
          <h2>Add a paused campaign</h2>
          <form className={styles.form} onSubmit={(e) => { e.preventDefault(); void act("/campaigns", { platform: text(e, "platform"), name: text(e, "name"), role: text(e, "role"), external_id: text(e, "ext") || null }, "Added, paused. Follow the checklist."); }}>
            <Field id="c-name" label="Name"><input id="c-name" name="name" required maxLength={120} /></Field>
            <Field id="c-platform" label="Platform"><select id="c-platform" name="platform">{Object.entries(PLATFORMS).map(([k, v]) => <option key={k} value={k}>{v}</option>)}</select></Field>
            <Field id="c-role" label="What it is for"><select id="c-role" name="role">{Object.entries(ROLES).map(([k, v]) => <option key={k} value={k}>{v}</option>)}</select></Field>
            <Field id="c-ext" label="Platform id, only if it already exists there"><input id="c-ext" name="ext" maxLength={64} autoComplete="off" /></Field>
            <div className="row"><button className="button">Add paused campaign</button></div>
          </form>
        </div>
      ) : null}
      {d.can_sign && d.campaigns.length > 0 && d.pieces.length > 0 ? (
        <div className={styles.section}>
          <h2>Add an ad from an approved piece</h2>
          <form className={styles.form} onSubmit={(e) => { e.preventDefault(); void act(`/campaigns/${text(e, "campaign")}/ads`, { variant_id: text(e, "piece") }, "Added, paused. Follow the checklist."); }}>
            <Field id="a-campaign" label="Campaign"><select id="a-campaign" name="campaign">{d.campaigns.map((x) => <option key={x.id} value={x.id}>{x.name}</option>)}</select></Field>
            <Field id="a-piece" label="Piece"><select id="a-piece" name="piece">{d.pieces.map((v) => <option key={v.id} value={v.id}>{v.text}</option>)}</select></Field>
            <div className="row"><button className="button">Add paused ad</button></div>
          </form>
        </div>
      ) : null}
      {d.can_sign && d.campaigns.length > 0 ? (
        <div className={styles.section}>
          <h2>Tell the platforms what became a sale</h2>
          <Outcomes act={act} />
        </div>
      ) : null}
    </section>
  );
}
