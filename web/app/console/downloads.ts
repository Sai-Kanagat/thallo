// Thallo - Copyright (C) 2026 Sai Prathyaksh Kanagat. Licensed under AGPL-3.0-or-later. See LICENSE.
import { ApiError, get, getSession } from "@/lib/api";

import { type Memo, renderReport } from "./whitelabel";

type Brand = { tenant_id: string; name: string; operator: string };
export type DownloadKind = "report" | "handover";

export async function prepareDownload(brand: Brand, kind: DownloadKind) {
  const session = await getSession();
  const role = session.tenant?.role;
  if (!session.authenticated || session.tenant?.tenant_id !== brand.tenant_id ||
      (role !== "operator" && role !== "founder")) {
    throw new Error("Open this business with an operator or founder membership to download its files.");
  }

  let blob: Blob;
  let filename: string;
  if (kind === "report") {
    const memo = await get<Memo>("/api/reports/memo");
    blob = new Blob([renderReport(memo, brand.name, brand.operator)], { type: "text/html;charset=utf-8" });
    filename = "monthly-report.html";
  } else {
    // Bind this POST to the exact session inspected above. The server validates CSRF and membership.
    const response = await fetch("/api/reports/export", {
      method: "POST",
      credentials: "same-origin",
      cache: "no-store",
      headers: { "x-csrf-token": session.csrf_token },
    });
    if (!response.ok) {
      const body = await response.json().catch(() => null);
      throw new ApiError(response.status, "export_failed",
        typeof body?.message === "string" ? body.message : "The handover could not be downloaded.");
    }
    if (response.headers.get("content-type")?.split(";")[0] !== "application/zip") {
      throw new Error("The server did not return a handover archive.");
    }
    blob = await response.blob();
    filename = "client-export.zip";
  }

  // Switching businesses rotates CSRF even when the person switches away and back.
  const current = await getSession();
  if (current.tenant?.tenant_id !== brand.tenant_id || current.csrf_token !== session.csrf_token ||
      !current.authenticated || current.tenant.role !== role) {
    throw new Error("Your business session changed. Open this business and try the download again.");
  }
  return { blob, filename };
}

export function saveDownload({ blob, filename }: Awaited<ReturnType<typeof prepareDownload>>) {
  const url = URL.createObjectURL(blob);
  const link = document.createElement("a");
  link.href = url;
  link.download = filename;
  document.body.append(link);
  try {
    link.click();
  } finally {
    link.remove();
    window.setTimeout(() => URL.revokeObjectURL(url), 1000);
  }
}
