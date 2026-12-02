"""Cleura — public price list behind cleura.com/cloud-pricing (no authentication).

The endpoint is the WordPress REST route Cleura's own pricing page loads. It
lists unit rates per zone (per vCPU-hour, per GB-RAM-hour, ...) and no flavors:
a server costs cores x core rate + GB RAM x RAM rate. The shapes this dataset
tracks, and the rate each one is billed at, are kept by hand in
data/cleura_flavors.json and priced from the fetched rates.
"""

from __future__ import annotations

import json
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from pathlib import Path
from typing import Any

from . import common
from .common import HOURS_PER_MONTH

PRICING_URL = "https://cleura.com/wp-json/custom-api/v1/pricing-list/EUR"
FLAVORS_PATH = Path(__file__).parent / "data" / "cleura_flavors.json"
CURRENCY = "EUR"

#: The price file carries one price per shape under location "eu", so a single
#: zone has to supply it. Kna1 is the zone cleura.com/cloud-pricing fills its
#: public table from (the page renders zones[0], which is Kna1). The zone is
#: looked up by region code, never by position.
PRICE_REGION = "Kna1"

#: One instance comes out per map entry, so the floor guards the map: these are
#: the three shapes prices/cleura.json has carried since it was hand-kept.
MIN_INSTANCES = 3

SPEC_FIELDS = ("name", "vcpu", "ram_gb", "disk_gb", "disk_type", "architecture", "location", "category")
RATE_FIELDS = ("cpu_rate", "ram_rate")


def load_flavors(path: Path = FLAVORS_PATH) -> dict:
    return json.loads(path.read_text())


def parse_rate(value: Any, label: str) -> Decimal:
    """An upstream rate as an exact decimal.

    The API mixes JSON numbers and numeric strings. Going through ``str``
    keeps the digits upstream published (0.01009, not its binary float
    neighbour), so a product like 0.0185 x 730 = 13.505 rounds the same way on
    every run.
    """
    if isinstance(value, bool) or not isinstance(value, (int, float, str)):
        raise common.FetchError(f"Cleura {label} is not a number: {value!r}")
    try:
        rate = Decimal(str(value).strip())
    except InvalidOperation:
        raise common.FetchError(f"Cleura {label} is not a number: {value!r}") from None
    if not rate.is_finite() or rate <= 0:
        raise common.FetchError(f"Cleura {label} is not a positive price: {value!r}")
    return rate


def zone_tables(data: Any) -> dict[str, dict]:
    """The ``prices`` table of every zone, keyed by region code."""
    if not isinstance(data, dict):
        raise common.FetchError(f"Cleura price list is not a JSON object: {type(data).__name__}")

    currency = data.get("currency")
    code = currency.get("code") if isinstance(currency, dict) else None
    if code != CURRENCY:
        raise common.FetchError(f"Cleura price list currency is {code!r}, expected {CURRENCY!r}")

    zones = data.get("zones")
    if not isinstance(zones, list) or not zones:
        raise common.FetchError("Cleura price list has no zones")

    tables: dict[str, dict] = {}
    for zone in zones:
        region = zone.get("region") if isinstance(zone, dict) else None
        if not isinstance(region, str) or not region:
            raise common.FetchError("Cleura price list has a zone without a region code")
        if region in tables:
            raise common.FetchError(f"Cleura price list has zone {region!r} twice")
        prices = zone.get("prices")
        if not isinstance(prices, dict):
            raise common.FetchError(f"Cleura zone {region} has no prices table")
        tables[region] = prices
    return tables


def _zone_rate(prices: dict, key: str, region: str) -> Decimal:
    entry = prices.get(key)
    if not isinstance(entry, dict) or "per_hour" not in entry:
        raise common.FetchError(f"Cleura zone {region} has no per_hour price for {key!r}")
    return parse_rate(entry["per_hour"], f"{region} {key}.per_hour")


def read_rates(data: Any, keys: set[str], region: str = PRICE_REGION) -> dict[str, Decimal]:
    """Hourly EUR rates for ``keys``, taken from the zone with this region code."""
    tables = zone_tables(data)
    if region not in tables:
        raise common.FetchError(f"Cleura price list has no zone {region!r} (zones: {sorted(tables)})")

    rates = {key: _zone_rate(tables[region], key, region) for key in sorted(keys)}

    # Every zone costs the same today, which is what lets one zone stand for
    # location "eu". Once they drift apart, which zone the file should track is
    # a decision for a person, not something to settle by picking one here.
    for other, prices in tables.items():
        for key, rate in rates.items():
            other_rate = _zone_rate(prices, key, other)
            if other_rate != rate:
                raise common.FetchError(
                    f"Cleura zones no longer share one price: {key} is {rate}/h in {region} "
                    f"but {other_rate}/h in {other}"
                )
    return rates


def _check_flavors(flavors: Any) -> None:
    if not isinstance(flavors, dict):
        raise common.FetchError(f"cleura_flavors.json is not a JSON object: {type(flavors).__name__}")

    for flavor_id, spec in flavors.items():
        missing = [f for f in SPEC_FIELDS + RATE_FIELDS if not isinstance(spec, dict) or f not in spec]
        if missing:
            raise common.FetchError(f"cleura_flavors.json entry {flavor_id!r} lacks {', '.join(missing)}")
        for field in ("vcpu", "ram_gb"):
            size = spec[field]
            if isinstance(size, bool) or not isinstance(size, (int, float)) or size <= 0:
                raise common.FetchError(f"cleura_flavors.json entry {flavor_id!r} has an invalid {field}: {size!r}")


def _rounded(value: Decimal, quantum: str) -> float:
    return float(value.quantize(Decimal(quantum), rounding=ROUND_HALF_UP))


def build_instances(flavors: dict, rates: dict[str, Decimal]) -> list[dict]:
    instances = []
    for flavor_id, spec in flavors.items():
        hourly = (
            Decimal(str(spec["vcpu"])) * rates[spec["cpu_rate"]]
            + Decimal(str(spec["ram_gb"])) * rates[spec["ram_rate"]]
        )
        instances.append({
            "id": flavor_id,
            "name": spec["name"],
            "vcpu": spec["vcpu"],
            "ram_gb": spec["ram_gb"],
            "disk_gb": spec["disk_gb"],
            "disk_type": spec["disk_type"],
            "price_hourly": _rounded(hourly, "0.0001"),
            # From the unrounded hourly sum, not the API's est_per_month:
            # that estimate is a 720-hour month.
            "price_monthly": _rounded(hourly * HOURS_PER_MONTH, "0.01"),
            "currency": CURRENCY,
            "architecture": spec["architecture"],
            "location": spec["location"],
            "category": spec["category"],
        })
    return instances


def parse_pricing(data: Any, flavors: dict) -> list[dict]:
    """Price every shape in ``flavors`` from the price list response."""
    _check_flavors(flavors)
    keys = {spec[field] for spec in flavors.values() for field in RATE_FIELDS}
    instances = build_instances(flavors, read_rates(data, keys))

    if len(instances) < MIN_INSTANCES:
        raise common.FetchError(
            f"only {len(instances)} Cleura instances priced from cleura_flavors.json, "
            f"expected at least {MIN_INSTANCES}"
        )
    return instances


def fetch(ctx: common.Context) -> dict:
    instances = parse_pricing(ctx.http_get_json(PRICING_URL), load_flavors())

    return {
        "provider": "cleura",
        "fetched_at": common.now_iso(),
        "source": PRICING_URL,
        "source_url": PRICING_URL,
        "manual": False,
        "instances": instances,
    }
