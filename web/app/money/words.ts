// Thallo - Copyright (C) 2026 Sai Prathyaksh Kanagat. Licensed under AGPL-3.0-or-later. See LICENSE.
export type Campaign = {
  id: string; platform: string; name: string; role: string; state: string; external_id: string | null;
  daily_budget: string | null; spend_total: string | null; days: number; tracked_visits: number; booked: number;
  cost_per_booking: string | null; target_cost: string | null;
  ads: { id: string; state: string; external_id: string | null }[];
};
export type Proposal = {
  id: string; campaign_id: string; state: string; from_daily: string; to_daily: string; reason: string;
  window: string; rule: string; ad_id: string | null; sha256: string;
};
export type Change = { id: string; campaign_id: string; kind: string; reason: string; steps: string[]; note: string | null };
export type Money = {
  currency: string; allowable: string | null; campaigns: Campaign[]; proposals: Proposal[]; changes: Change[];
  pieces: { id: string; channel: string; text: string }[]; last_import: string | null; can_sign: boolean; can_edit: boolean;
};

export const PLATFORMS: Record<string, string> = { meta: "Meta", google_ads: "Google Ads", linkedin: "LinkedIn" };
export const ROLES: Record<string, string> = {
  local_social: "Local social", brand_search: "Search on your name", high_intent_search: "Search with intent to buy",
  boost: "Boost a piece that beat its forecast", retargeting: "People who visited", account_list: "Named accounts",
};
export const STATES: Record<string, string> = {
  created_paused: "Paused, never run", active: "Running", paused: "Paused", archived: "Archived",
  proposed: "Waiting for a signature", signed: "Signed, not applied", applied: "Applied, read it back",
  apply_failed: "Did not match",
};
export const RULES: Record<string, string> = { person: "Proposed by a person", stop_3A: "Stopping rule: three times the allowable cost" };

// The string from the API is shown as it is: no rounding in the browser.
export const money = (value: string, currency: string) => `${currency} ${value}`;
