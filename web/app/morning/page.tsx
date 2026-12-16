// Thallo - Copyright (C) 2026 Sai Prathyaksh Kanagat. Licensed under AGPL-3.0-or-later. See LICENSE.
"use client";

import { Failure, Loading } from "@/components/States";
import { useLoad } from "@/lib/useLoad";

import styles from "./morning.module.css";

type Morning = {
  business: string;
  currency: string;
  timezone: string;
  as_of: string;
  report_day: string;
  outbound: {
    publication_id: string;
    channel: string;
    sent_at: string;
    text: string;
    metrics: Record<string, number>;
    missing_metrics: string[];
    metrics_as_of: string | null;
  }[];
  cost_per_customer: {
    channel: string;
    spend: string | null;
    won_customers: number;
    cost_per_customer: string | null;
    currency: string;
    window_days: number;
    attribution: string;
  }[];
  waiting: {
    kind: "unanswered_lead" | "upcoming_booking";
    lead_id: string | null;
    state: string;
    owner: string;
    created_at: string;
    waiting_hours: number;
    booking_kind?: string;
  }[];
  leaks: { kind: string; campaign: string; channel: string; spend: string; currency: string }[];
  unanswered_leads: number;
  quote_tracking: { available: boolean; expired_quotes: number | null };
  windows: { cost_and_leaks_days: number };
};

function amount(value: string | null, currency: string) {
  if (value === null) return "Not measurable yet";
  return new Intl.NumberFormat(undefined, { style: "currency", currency }).format(Number(value));
}

function dateLabel(value: string, timezone: string, options: Intl.DateTimeFormatOptions = {}) {
  return new Intl.DateTimeFormat(undefined, { dateStyle: "medium", ...options, timeZone: timezone })
    .format(new Date(value));
}

function localDayLabel(value: string) {
  const date = new Date(value + "T00:00:00Z");
  return Number.isNaN(date.getTime()) ? value : dateLabel(date.toISOString(), "UTC");
}

function metricsText(metrics: Record<string, number>, missing: string[]) {
  const known = Object.entries(metrics).map(([key, value]) => `${key.replaceAll("_", " ")} ${value}`).join(" · ");
  const unknown = missing.length ? `Not returned: ${missing.join(", ")}.` : "No metrics returned yet.";
  return known || unknown;
}

export default function MorningPage() {
  const [load, reload] = useLoad<Morning>("/api/morning");
  if (load.state === "loading") return <Loading what="this morning's report" />;
  if (load.state === "error") return <Failure error={load.error} onRetry={reload} />;

  const data = load.data;
  return (
    <article className={styles.page}>
      <header className={styles.header}>
        <div>
          <h1 className="page-title">Morning, {data.business}</h1>
          <p className="page-sub">Yesterday, {localDayLabel(data.report_day)}. Cost and leaks cover the last {data.windows.cost_and_leaks_days} days.</p>
        </div>
        <button type="button" className="button" onClick={reload}>Refresh</button>
      </header>

      <section className={styles.section} aria-labelledby="outbound-title">
        <h2 id="outbound-title">What went out, and what it did</h2>
        {data.outbound.length === 0 ? <p className={styles.quiet}>Nothing was recorded as sent yesterday.</p> : (
          <ol className={styles.outbound}>
            {data.outbound.map((item) => (
              <li key={item.publication_id} className={styles.outboundRow}>
                <div className={styles.outboundMeta}>
                  <strong>{item.channel.replaceAll("_", " ")}</strong>
                  <time dateTime={item.sent_at}>{dateLabel(item.sent_at, data.timezone, { timeStyle: "short" })}</time>
                </div>
                <p className={styles.copy}>{item.text || "Published item"}</p>
                <p className={styles.quiet}>{metricsText(item.metrics, item.missing_metrics)}</p>
                {item.metrics_as_of ? <p className={styles.fine}>Metrics checked {dateLabel(item.metrics_as_of, data.timezone, { dateStyle: "short", timeStyle: "short" })}</p> : null}
              </li>
            ))}
          </ol>
        )}
      </section>

      <section className={styles.section} aria-labelledby="cost-title">
        <h2 id="cost-title">Cost per won customer, by channel</h2>
        {data.cost_per_customer.length === 0 ? <p className={styles.quiet}>There is no recorded ad spend or attributed won customer in this period.</p> : (
          <div className={styles.tableWrap}>
            <table className={styles.table}>
              <thead><tr><th>Channel</th><th>Spend</th><th>Won customers</th><th>Cost per customer</th></tr></thead>
              <tbody>{data.cost_per_customer.map((item) => (
                <tr key={item.channel}>
                  <th scope="row">{item.channel.replaceAll("_", " ")}</th>
                  <td>{amount(item.spend, item.currency)}</td>
                  <td>{item.won_customers}</td>
                  <td>{amount(item.cost_per_customer, item.currency)}</td>
                </tr>
              ))}</tbody>
            </table>
          </div>
        )}
        <p className={styles.fine}>A customer means a recorded won outcome. Attribution follows the first touch through an ad to its campaign platform. Missing attribution is not guessed.</p>
      </section>

      <section className={styles.section} aria-labelledby="waiting-title">
        <h2 id="waiting-title">Waiting on a person</h2>
        {data.waiting.length === 0 ? <p className={styles.quiet}>No unanswered leads or upcoming bookings are waiting in the recorded queue.</p> : (
          <ul className={styles.list}>
            {data.waiting.map((item, index) => (
              <li key={`${item.kind}-${item.lead_id ?? "none"}-${item.created_at}-${index}`} className={styles.listRow}>
                <div>
                  <strong>{item.kind === "unanswered_lead" ? "Unanswered lead" : `Upcoming ${item.booking_kind ?? "booking"}`}</strong>
                  <span className={styles.quiet}> · {item.state.replaceAll("_", " ")}</span>
                </div>
                <span className={styles.owner}>{item.owner}</span>
                {item.kind === "unanswered_lead" ? <span className={styles.fine}>Waiting {item.waiting_hours} hours</span> : null}
              </li>
            ))}
          </ul>
        )}
      </section>

      <section className={styles.section} aria-labelledby="leaks-title">
        <h2 id="leaks-title">Money leaking</h2>
        {data.leaks.length === 0 ? <p className={styles.quiet}>No campaign with recorded spend and zero attributed leads was found.</p> : (
          <ul className={styles.list}>
            {data.leaks.map((item) => (
              <li key={item.campaign} className={styles.listRow}>
                <strong>{item.campaign}</strong>
                <span>{item.channel.replaceAll("_", " ")}</span>
                <span className={styles.money}>{amount(item.spend, item.currency)}</span>
                <span className={styles.fine}>spent, no attributed leads</span>
              </li>
            ))}
          </ul>
        )}
        <p className={styles.quiet}>{data.unanswered_leads} unanswered lead{data.unanswered_leads === 1 ? "" : "s"} in the queue.</p>
        <p className={styles.fine}>{data.quote_tracking.available
          ? `${data.quote_tracking.expired_quotes ?? 0} expired quotes.`
          : "Expired quotes are not available because quote tracking is not present in this build."}</p>
      </section>

      <footer className={styles.footer}>Updated {dateLabel(data.as_of, data.timezone, { dateStyle: "medium", timeStyle: "short" })}</footer>
    </article>
  );
}
