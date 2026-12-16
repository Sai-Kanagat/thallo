// Thallo - Copyright (C) 2026 Sai Prathyaksh Kanagat. Licensed under AGPL-3.0-or-later. See LICENSE.
import { afterEach, describe, expect, it, vi } from "vitest";

import { get, getSession } from "@/lib/api";

import { prepareDownload } from "./downloads";
import { renderReport } from "./whitelabel";

vi.mock("@/lib/api", async (importOriginal) => ({
  ...await importOriginal<typeof import("@/lib/api")>(),
  get: vi.fn(),
  getSession: vi.fn(),
}));

const brand = { tenant_id: "one", name: "One", operator: "Studio" };
const session = {
  authenticated: true,
  csrf_token: "fixture",
  tenant: { tenant_id: "one", tenant_name: "One", role: "operator", display_name: "Operator" },
};

afterEach(() => {
  vi.resetAllMocks();
  vi.unstubAllGlobals();
});

describe("operator downloads", () => {
  it("uses the memo and renders a standalone report", async () => {
    vi.mocked(getSession).mockResolvedValue(session);
    vi.mocked(get).mockResolvedValue({ period: "2026-01", sections: [{ title: "Goals met", lines: ["No data."] }] });
    const result = await prepareDownload(brand, "report");
    expect(get).toHaveBeenCalledWith("/api/reports/memo");
    expect(result.filename).toBe("monthly-report.html");
    expect(result.blob.type).toBe("text/html;charset=utf-8");
  });

  it("escapes report data and displays the named business and operator", () => {
    const html = renderReport({
      period: "2026-01",
      sections: [{ title: "<sample>", lines: ["A & B", "<script>alert(1)</script>"] }],
    }, "One <Two>", "Studio");
    const doc = new DOMParser().parseFromString(html, "text/html");
    expect(doc.title).toBe("One <Two> | Monthly report");
    expect(doc.body.textContent).toContain("Prepared by Studio");
    expect(doc.body.textContent).toContain("<script>alert(1)</script>");
    expect(doc.querySelector("script")).toBeNull();
    expect(doc.querySelector("li")?.textContent).toBe("A & B");
  });

  it("refuses a different business before requesting an export", async () => {
    vi.mocked(getSession).mockResolvedValue(session);
    const fetch = vi.fn();
    vi.stubGlobal("fetch", fetch);
    await expect(prepareDownload({ ...brand, tenant_id: "two" }, "handover")).rejects.toThrow("Open this business");
    expect(fetch).not.toHaveBeenCalled();
  });

  it("refuses a session rotation before saving the report", async () => {
    vi.mocked(getSession).mockResolvedValueOnce(session).mockResolvedValueOnce({ ...session, csrf_token: "rotated" });
    vi.mocked(get).mockResolvedValue({ period: "2026-01", sections: [] });
    await expect(prepareDownload(brand, "report")).rejects.toThrow("session changed");
  });

  it("downloads the existing ZIP using the inspected session's CSRF value", async () => {
    vi.mocked(getSession).mockResolvedValue(session);
    const zip = new Blob(["fixture"], { type: "application/zip" });
    const fetch = vi.fn().mockResolvedValue({
      ok: true, headers: new Headers({ "content-type": "application/zip" }), blob: async () => zip,
    });
    vi.stubGlobal("fetch", fetch);
    await expect(prepareDownload(brand, "handover")).resolves.toEqual({ blob: zip, filename: "client-export.zip" });
    expect(fetch).toHaveBeenCalledWith("/api/reports/export", expect.objectContaining({
      method: "POST", headers: { "x-csrf-token": "fixture" },
    }));
  });
});
