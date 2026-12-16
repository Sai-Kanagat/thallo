// Thallo - Copyright (C) 2026 Sai Prathyaksh Kanagat. Licensed under AGPL-3.0-or-later. See LICENSE.
export type Memo = {
  period: string;
  sections: { title: string; lines: string[] }[];
};

function escape(value: string) {
  return value.replaceAll("&", "&amp;").replaceAll("<", "&lt;").replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;").replaceAll("'", "&#39;");
}

export function renderReport(memo: Memo, brand: string, operator: string): string {
  const title = escape(brand + " | Monthly report");
  const sections = memo.sections.map(({ title, lines }) =>
    `<section><h2>${escape(title)}</h2><ul>${lines.map((line) => `<li>${escape(line)}</li>`).join("")}</ul></section>`
  ).join("");
  return `<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'">
<title>${title}</title>
<style>
body { max-width: 46rem; margin: 3rem auto; padding: 0 1rem; color: #222; font: 1rem/1.55 system-ui, sans-serif; }
header { border-bottom: 2px solid; padding-bottom: 1rem; }
h1, h2 { line-height: 1.2; overflow-wrap: anywhere; }
h2 { font-size: 1.2rem; }
li { margin-block: .4rem; overflow-wrap: anywhere; }
@media print { body { margin: 0; padding: 0; } h2 { break-after: avoid; } }
</style>
</head>
<body><main>
<header><h1>${title}</h1><p>${escape(memo.period)}</p><p>Prepared by ${escape(operator)}</p></header>
${sections}
</main></body>
</html>`;
}
