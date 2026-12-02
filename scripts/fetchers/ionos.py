"""IONOS Cloud — official price list, published as Markdown (no authentication).

IONOS has no public pricing API and no instance catalog: a server is any number
of cores plus any amount of RAM, each billed per hour. The price list is a
docs.ionos.com page that is also served as Markdown; it states that prices are
net ("Preise sind Nettopreise"). The instance shapes are therefore hand-kept in
data/ionos_flavors.json and only the unit rates are read from upstream:

    price_hourly = vcpu x core rate + ram_gb x RAM rate

The rates are the Managed Kubernetes node rates, which is what prices/ionos.json
has always tracked. The Compute Engine tables further up the same page use the
same row labels ("vCPU", "1 GB") at other prices, so every rate is addressed by
its exact headline, table header and row label.
"""

from __future__ import annotations

import json
import re
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path

from . import common
from .common import HOURS_PER_MONTH

PRICE_LIST_URL = "https://docs.ionos.com/cloud/support/general-information/price-list/ionos-cloud-gmbh-de.md"
FLAVORS_PATH = Path(__file__).parent / "data" / "ionos_flavors.json"

#: The sentence that makes the list a net price list. If it goes, the rates
#: below can no longer be assumed to exclude VAT.
NET_PRICE_STATEMENT = "Preise sind Nettopreise"

#: Every rate table must price per hour; a "Preis pro 30 Tage" column under the
#: same headline would be a different unit, not a new price.
PRICE_COLUMN = "Preis pro Stunde"

#: rate_group in data/ionos_flavors.json -> where its two rates are on the page:
#: the headline, then (first header cell of the table, row label) for one core
#: and for one GB of RAM. Both sections also hold a "Cloud Savings Plans" table
#: (1- and 3-year commitments); it has another header and is never read.
RATE_GROUPS: dict[str, dict] = {
    "vcpu": {
        "headline": "vCPU für Managed Kubernetes",
        "cpu": ("CPU-Typ", "vCPU"),
        "ram": ("RAM", "1 GB"),
    },
    "dedicated_core": {
        "headline": "Dedicated Core für Managed Kubernetes",
        "cpu": ("CPU-Typ", "Dedicated Core"),
        "ram": ("RAM", "1 GB"),
    },
}

#: The map holds 24 shapes (Dec 2026). Fewer than this means the map file was
#: truncated, not that IONOS sells less.
MIN_INSTANCES = 20

_HEADLINE = re.compile(r"^#{1,6}\s+(.*?)\s*$")
_SEPARATOR_CELL = re.compile(r"^:?-+:?$")
#: One decimal separator at most. The page writes "0,017€" and "0,04 €", and
#: in one table "0.047 €"; anything after the number is the unit.
_PRICE = re.compile(r"(\d+(?:[.,]\d+)?)\s*(.*)")


def load_flavors(path: Path = FLAVORS_PATH) -> dict:
    return json.loads(path.read_text())


def _section(markdown: str, headline: str) -> list[str]:
    """The lines under the one headline with exactly this text, up to the next headline."""
    lines = markdown.splitlines()
    starts = [
        i for i, line in enumerate(lines)
        if (m := _HEADLINE.match(line)) and m.group(1) == headline
    ]
    if len(starts) != 1:
        raise common.FetchError(
            f"IONOS price list: expected one headline {headline!r}, found {len(starts)}"
        )

    body = []
    for line in lines[starts[0] + 1:]:
        if _HEADLINE.match(line):
            break
        body.append(line)
    return body


def _cells(line: str) -> list[str]:
    return [cell.strip() for cell in re.split(r"(?<!\\)\|", line.strip()[1:-1])]


def _tables(lines: list[str], headline: str) -> list[tuple[list[str], list[list[str]]]]:
    """(header cells, data rows) for every Markdown table in ``lines``."""
    groups: list[list[str]] = []
    current: list[str] = []
    for line in lines + [""]:
        stripped = line.strip()
        if stripped.startswith("|") and stripped.endswith("|") and len(stripped) > 1:
            current.append(stripped)
        elif current:
            groups.append(current)
            current = []

    tables = []
    for group in groups:
        rows = [_cells(line) for line in group]
        if len(rows) < 2 or not all(_SEPARATOR_CELL.match(cell) for cell in rows[1]):
            raise common.FetchError(
                f"IONOS price list: malformed table under {headline!r}: {group[0]!r}"
            )
        tables.append((rows[0], rows[2:]))
    return tables


def _parse_price(cell: str, where: str) -> Decimal:
    match = _PRICE.fullmatch(cell)
    if not match:
        raise common.FetchError(f"IONOS price list: no parseable price for {where}: {cell!r}")

    number, unit = match.groups()
    if unit != "€":
        raise common.FetchError(
            f"IONOS price list: price for {where} is not a plain € amount: {cell!r}"
        )

    value = Decimal(number.replace(",", "."))
    if value <= 0:
        raise common.FetchError(f"IONOS price list: price for {where} is not positive: {cell!r}")
    return value


def _rate(tables: list, headline: str, table: str, row: str) -> tuple[Decimal, list[str]]:
    """The hourly rate in row ``row`` of the table whose first header cell is ``table``.

    Also returns the labels of the other rows of that table: a rate IONOS added
    next to the tracked one, which no hand-kept shape refers to yet.
    """
    where = f"{headline!r} / {table!r}"
    matching = [t for t in tables if t[0][0] == table]
    if len(matching) != 1:
        raise common.FetchError(
            f"IONOS price list: expected one table {table!r} under {headline!r}, found {len(matching)}"
        )
    header, rows = matching[0]

    if header.count(PRICE_COLUMN) != 1:
        raise common.FetchError(
            f"IONOS price list: table {where} has no single {PRICE_COLUMN!r} column: {header!r}"
        )
    column = header.index(PRICE_COLUMN)

    if any(len(r) != len(header) for r in rows):
        raise common.FetchError(f"IONOS price list: table {where} has a row with a different cell count")

    hits = [r for r in rows if r[0] == row]
    if len(hits) != 1:
        raise common.FetchError(
            f"IONOS price list: expected one row {row!r} in table {where}, found {len(hits)}"
        )

    others = [r[0] for r in rows if r[0] != row]
    return _parse_price(hits[0][column], f"{where} / {row!r}"), others


def parse_rates(markdown: str) -> tuple[dict[str, dict[str, Decimal]], list[str]]:
    """Hourly core and RAM rate per rate group, plus the untracked rows of those tables."""
    rates: dict[str, dict[str, Decimal]] = {}
    unknown: list[str] = []

    for group, spec in RATE_GROUPS.items():
        headline = spec["headline"]
        tables = _tables(_section(markdown, headline), headline)
        rates[group] = {}
        for part in ("cpu", "ram"):
            table, row = spec[part]
            rates[group][part], others = _rate(tables, headline, table, row)
            unknown.extend(f"{headline} / {table} / {label}" for label in others)

    return rates, sorted(unknown)


def build_instances(flavors: dict, rates: dict[str, dict[str, Decimal]]) -> list[dict]:
    """One instance per hand-kept shape, in map order, priced from ``rates``."""
    instances = []
    for flavor_id, shape in flavors.items():
        try:
            group = shape["rate_group"]
            if group not in rates:
                raise common.FetchError(
                    f"ionos_flavors.json: {flavor_id!r} has unknown rate_group {group!r}"
                )

            # Decimal keeps the sum exact, so the hourly price needs no rounding
            # and the monthly one rounds the same way on every run.
            hourly = (
                Decimal(str(shape["vcpu"])) * rates[group]["cpu"]
                + Decimal(str(shape["ram_gb"])) * rates[group]["ram"]
            )
            monthly = (hourly * HOURS_PER_MONTH).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)

            instances.append({
                "id": flavor_id,
                "name": shape["name"],
                "vcpu": shape["vcpu"],
                "ram_gb": shape["ram_gb"],
                "disk_gb": shape["disk_gb"],
                "disk_type": shape["disk_type"],
                "price_hourly": float(hourly),
                "price_monthly": float(monthly),
                "currency": "EUR",
                "architecture": shape["architecture"],
                "location": shape["location"],
                "category": shape["category"],
                "notes": shape["notes"],
            })
        except KeyError as exc:
            raise common.FetchError(f"ionos_flavors.json: {flavor_id!r} is missing {exc}") from exc

    return instances


def fetch(ctx: common.Context) -> dict:
    markdown = ctx.http_get_text(PRICE_LIST_URL)

    if not isinstance(markdown, str) or NET_PRICE_STATEMENT not in markdown:
        raise common.FetchError(
            f"IONOS price list no longer states {NET_PRICE_STATEMENT!r}; net prices cannot be assumed"
        )

    rates, unknown = parse_rates(markdown)
    instances = build_instances(load_flavors(), rates)

    if len(instances) < MIN_INSTANCES:
        raise common.FetchError(
            f"only {len(instances)} IONOS shapes in ionos_flavors.json, expected at least {MIN_INSTANCES}"
        )

    return {
        "provider": "ionos",
        "fetched_at": common.now_iso(),
        "source": PRICE_LIST_URL,
        "source_url": PRICE_LIST_URL,
        "manual": False,
        "instances": instances,
        # Always set, even when empty: the merge onto the existing file would
        # otherwise never clear a stale list from a prior run.
        "unknown_plan_codes": unknown,
    }
