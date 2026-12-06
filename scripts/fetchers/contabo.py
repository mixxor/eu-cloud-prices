"""Contabo — pricing pages plus the catalog endpoint they call (no authentication).

Contabo has no documented price API. Its pricing pages render every plan card
from a CMS product whose id sits in a ``data-product-id`` attribute, and the
page scripts load that product from ``/en/catalog/product``. The ids are opaque
and change when a product is re-created, so they are read from the pages on
every run and never stored here.

``price.EUR`` is the recurring monthly list price of the 1-month term, net of
VAT: the page scripts treat it as the net amount and multiply by the visitor's
VAT rate for the gross one. The big number on a plan card is lower because it
is the 24-month rate (price minus that term's ``periods[].discount`` / 24).
Term discounts and the one-off setup fee of the 1-month term are not part of
the recurring list price and are ignored.
"""

from __future__ import annotations

import re
from typing import Any

from . import common
from .common import HOURS_PER_MONTH

PAGE_URLS = (
    "https://contabo.com/en/vps/",
    "https://contabo.com/en/vps-performance/",
)
PRODUCT_URL = "https://contabo.com/en/catalog/product?preview=false&productId={product_id}"

SOURCE = (
    "contabo.com/en/vps + /en/vps-performance, read from the catalog endpoint the pages call "
    "(1-month term, excl. VAT, without the one-off setup fee; the large card price is the "
    "24-month rate, 10-25% lower depending on the plan)"
)

#: Tracked product lines by slug prefix, and the disk option the dataset
#: carries for each. Cloud VPS plans above the entry tier offer a choice at the
#: same price ("200GB SSD / 100GB NVMe"); the hand-maintained file always
#: recorded the SSD option, which is also the only one Cloud VPS 4 has. Cloud
#: VPS Plus is NVMe only. A line whose plans stop offering that option fails
#: the run: picking another disk is a decision for a person.
LINE_DISK_TYPE = {
    "cloud-vps-core": "ssd",
    "cloud-vps-plus": "nvme",
}

#: The plans prices/contabo.json carried when this fetcher replaced the manual
#: file. One of these becoming unreadable fails the run; an unreadable plan
#: outside the set is reported in ``unknown_plan_codes`` instead.
TRACKED_SLUGS = frozenset(
    f"{line}-{tier}" for line in LINE_DISK_TYPE for tier in (4, 6, 8, 12, 16, 18)
)

#: The catalog product has neither field; both are carried over from the
#: hand-maintained file. Both pages advertise AMD EPYC CPUs for these lines.
ARCHITECTURE = "x86"
LOCATION = "eu"

#: 12 plans in Dec 2026. Below this the pages were redesigned or half-loaded.
MIN_INSTANCES = 10
#: One catalog request per product on the pages; refuse to fan out further.
MAX_PRODUCTS = 24

_PRODUCT_ID_ATTR_RE = re.compile(r'data-product-id="([^"]*)"')
_PRODUCT_ID_RE = re.compile(r"[A-Za-z0-9_-]{1,64}")
_SLUG_RE = re.compile(rf"({'|'.join(map(re.escape, LINE_DISK_TYPE))})-(\d+)")
_CPU_RE = re.compile(r"(\d+) vCPU Cores?")
_RAM_RE = re.compile(r"(\d+) GB RAM")
_DISK_OPTION_RE = re.compile(r"(\d+) ?GB (SSD|NVMe)")


def discover_product_ids(html: str, url: str) -> list[str]:
    """Product ids of the plan cards on a pricing page, in page order, deduplicated.

    Every card appears several times (desktop grid, mobile grid, price and
    button element), so the same id repeats.
    """
    ids = list(dict.fromkeys(_PRODUCT_ID_ATTR_RE.findall(html)))
    if not ids:
        reason = "Cloudflare challenge page" if "Just a moment" in html else "page layout changed?"
        raise common.FetchError(f"contabo: no data-product-id on {url} ({reason})")
    for product_id in ids:
        # The id goes into a request URL, so anything but a plain CMS id is refused.
        if not _PRODUCT_ID_RE.fullmatch(product_id):
            raise common.FetchError(f"contabo: unexpected product id {product_id!r} on {url}")
    return ids


def _number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _list_price(product: dict, slug: str) -> float:
    price = product.get("price")
    if not isinstance(price, dict) or "EUR" not in price:
        raise common.FetchError(f"contabo {slug}: no EUR price, got {price!r}")
    eur = price["EUR"]
    if not _number(eur) or eur <= 0:
        raise common.FetchError(f"contabo {slug}: unparseable EUR price {eur!r}")

    # The page scripts cross out ``previousPrice`` when it is above ``price``,
    # i.e. ``price`` is then a promotional price. Which of the two is the list
    # price after the promotion ends cannot be told from here.
    previous = product.get("previousPrice")
    if previous is not None:
        if not isinstance(previous, dict) or not _number(previous.get("EUR")):
            raise common.FetchError(f"contabo {slug}: unexpected previousPrice {previous!r}")
        if previous["EUR"] > eur:
            raise common.FetchError(
                f"contabo {slug}: price {eur} is discounted from {previous['EUR']}; "
                "not publishing a promotional price"
            )

    periods = product.get("periods")
    if not isinstance(periods, list):
        raise common.FetchError(f"contabo {slug}: no billing periods")
    if sum(1 for p in periods if isinstance(p, dict) and p.get("length") == 1) != 1:
        raise common.FetchError(f"contabo {slug}: not offered on a 1-month term")
    return eur


def _spec(items: list, kind: str, slug: str) -> str:
    titles = [item.get("title") for item in items if isinstance(item, dict) and item.get("type") == kind]
    if len(titles) != 1 or not isinstance(titles[0], str):
        raise common.FetchError(f"contabo {slug}: expected exactly one {kind!r} spec, got {titles!r}")
    return titles[0].strip()


def _spec_int(items: list, kind: str, pattern: re.Pattern, slug: str) -> int:
    text = _spec(items, kind, slug)
    match = pattern.fullmatch(text)
    if not match:
        raise common.FetchError(f"contabo {slug}: unexpected {kind} spec {text!r}")
    return int(match.group(1))


def _disk_gb(items: list, disk_type: str, slug: str) -> int:
    text = _spec(items, "storage", slug)
    sizes = []
    for option in text.split(" / "):
        match = _DISK_OPTION_RE.fullmatch(option)
        if not match:
            raise common.FetchError(f"contabo {slug}: unexpected storage spec {text!r}")
        if match.group(2).lower() == disk_type:
            sizes.append(int(match.group(1)))
    if len(sizes) != 1:
        raise common.FetchError(f"contabo {slug}: storage spec {text!r} has no single {disk_type} option")
    return sizes[0]


def parse_product(product: dict, slug: str, disk_type: str) -> dict:
    """One schema instance from a catalog product, or FetchError if any field is unclear."""
    name = product.get("title")
    if not isinstance(name, str) or not name.strip():
        raise common.FetchError(f"contabo {slug}: no title")
    monthly = _list_price(product, slug)

    items = (product.get("specsCollection") or {}).get("items")
    if not isinstance(items, list):
        raise common.FetchError(f"contabo {slug}: no specsCollection.items")

    return {
        "id": slug,
        "name": name.strip(),
        "vcpu": _spec_int(items, "cpu", _CPU_RE, slug),
        "ram_gb": _spec_int(items, "ram", _RAM_RE, slug),
        "disk_gb": _disk_gb(items, disk_type, slug),
        "price_monthly": round(monthly, 2),
        "disk_type": disk_type,
        "price_hourly": round(monthly / HOURS_PER_MONTH, 4),
        "currency": "EUR",
        "architecture": ARCHITECTURE,
        "location": LOCATION,
    }


def _fetch_product(ctx: common.Context, product_id: str) -> tuple[dict, str]:
    url = PRODUCT_URL.format(product_id=product_id)
    try:
        product = ctx.http_get_json(url)
    except common.FetchError as exc:
        raise common.FetchError(
            f"contabo: catalog request for product {product_id} failed "
            f"(Cloudflare challenge or non-JSON answer?): {exc}"
        ) from exc

    if not isinstance(product, dict) or (product.get("sys") or {}).get("id") != product_id:
        raise common.FetchError(f"contabo: catalog answer for product {product_id} is not that product")
    slug = product.get("slug")
    if not isinstance(slug, str) or not slug:
        raise common.FetchError(f"contabo: product {product_id} has no slug")
    return product, slug


def fetch(ctx: common.Context) -> dict:
    product_ids: list[str] = []
    for url in PAGE_URLS:
        # per-page check: one page losing its cards must not pass because the other still has them
        for product_id in discover_product_ids(ctx.http_get_text(url), url):
            if product_id not in product_ids:
                product_ids.append(product_id)

    if len(product_ids) > MAX_PRODUCTS:
        raise common.FetchError(
            f"contabo: {len(product_ids)} products on the pricing pages, expected about 12; page layout changed?"
        )

    by_slug: dict[str, dict] = {}
    unknown: set[str] = set()
    for product_id in product_ids:
        product, slug = _fetch_product(ctx, product_id)
        if slug in by_slug or slug in unknown:
            raise common.FetchError(f"contabo: two products on the pricing pages share the slug {slug!r}")

        match = _SLUG_RE.fullmatch(slug)
        if product.get("type") != "vps" or not match:
            unknown.add(slug)
            continue
        try:
            by_slug[slug] = parse_product(product, slug, LINE_DISK_TYPE[match.group(1)])
        except common.FetchError:
            if slug in TRACKED_SLUGS:
                raise
            unknown.add(slug)

    if len(by_slug) < MIN_INSTANCES:
        raise common.FetchError(
            f"contabo: only {len(by_slug)} readable plans (expected at least {MIN_INSTANCES}); "
            f"unreadable: {sorted(unknown)}"
        )

    lines = list(LINE_DISK_TYPE)

    def order(slug: str) -> tuple[int, int]:
        line, tier = _SLUG_RE.fullmatch(slug).groups()
        return lines.index(line), int(tier)

    return {
        "provider": "contabo",
        "fetched_at": common.now_iso(),
        "source": SOURCE,
        "source_url": PAGE_URLS[0],
        "manual": False,
        "instances": [by_slug[slug] for slug in sorted(by_slug, key=order)],
        # Always set, even when empty: merge_price_file's shallow overlay
        # would otherwise never clear a stale list from a prior run.
        "unknown_plan_codes": sorted(unknown),
    }
