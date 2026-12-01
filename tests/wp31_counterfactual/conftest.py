"""WP-31 fixtures: the in-memory backend of WP-18 (a tenant, a founder, a fake clock, no network) and builders
for public pages, good ones and ones that break the cut-off."""
from __future__ import annotations

from datetime import date, timedelta

from tests.wp18_measure.conftest import mem, no_network, verifier  # noqa: F401

CUT_OFF = date(2026, 3, 1)
SUBJECT = "https://www.rossi-ceramics.example.com/"  # a made-up company; nothing here is real

SENTENCES = (
    "The workshop makes hand-glazed bowls and sells them to restaurants across the region.",
    "Every bowl is fired twice and checked by hand before it leaves the workshop.",
    "A team of six now works in the studio, up from two people at the start.",
    "Customers can book a glazing class on the first Saturday of each month.",
    "The studio takes back chipped pieces and turns them into tiles for the garden.",
    "Wholesale orders ship within five working days of payment being received.",
    "The owners say that visiting the studio is the best way to see the process.",
    "A small shop beside the workshop is open on weekday afternoons for walk in buyers.",
)


def page(n: int, *, host: str | None = None, cut_off: date = CUT_OFF, days_before: int | None = None,
         text: str | None = None, **over):
    """A good page: https, public host, dated before the cut-off, two or three clean sentences."""
    h = host or f"{'abcdefgh'[n % 4]}.rossi-ceramics.com"
    body = text or " ".join((SENTENCES[(2 * n) % 8], SENTENCES[(2 * n + 1) % 8], SENTENCES[(2 * n + 3) % 8]))
    d = cut_off - timedelta(days=days_before if days_before is not None else 20 * (n + 1))
    item = {"url": f"https://{h}/page-{n}", "published_on": d.isoformat(), "fetched_at": "2026-11-30T09:00:00+00:00",
            "text": body}
    item.update(over)
    return item


def good_pages(k: int = 5):
    return [page(i) for i in range(k)]
