"""metalstack.cloud — public PaymentService RPC (no authentication).

``GetDefaultPrices`` is the price list behind https://metalstack.cloud/en/prices:
the page embeds the same payload and renders ``unitAmountDecimal`` 1.25 with
``unitLabel`` "minute" as "€0.75 / hour". The amount is therefore euro cents
per minute; the API's own schema does not state the unit, so currency and unit
label are checked on every price that is used.

Only machine prices are taken from the API. Specs and the other per-instance
fields come from data/metalstack_flavors.json: the API's AssetService reports
physical cores and the disk in decimal GB (8 cores, 960 GB), the dataset tracks
hardware threads and GiB (16 threads, 894 GiB) as shown on the price page.
"""

from __future__ import annotations

import json
import math
from pathlib import Path
from typing import Any

from . import common
from .common import HOURS_PER_MONTH

API_URL = "https://api.metalstack.cloud/api.v1.PaymentService/GetDefaultPrices"
#: Human-readable rendering of the same price list. Never requested by the
#: fetcher: the RPC answers POST only, so it cannot serve as a link.
PRICE_PAGE_URL = "https://metalstack.cloud/en/prices"
SPECS_PATH = Path(__file__).parent / "data" / "metalstack_flavors.json"

COMPUTE_PRODUCT_TYPE = "PRODUCT_TYPE_COMPUTE"
CURRENCY = "eur"
UNIT_LABEL = "minute"
MINUTES_PER_HOUR = 60
CENTS_PER_EUR = 100

#: Every price is listed twice, as "<name>" and "<name>_metered" (the payment
#: processor's lookup key for the same product). Both spell one machine type.
METERED_SUFFIX = "_metered"

#: The map tracks three machine types. Losing one still yields a file (the
#: plausibility gate blocks the PR on the count drop); losing more means the
#: response changed shape.
MIN_INSTANCES = 2


def load_specs(path: Path = SPECS_PATH) -> dict:
    return json.loads(path.read_text())


def _machine_type(name: str) -> str:
    return name[: -len(METERED_SUFFIX)] if name.endswith(METERED_SUFFIX) else name


def _hourly_eur(entry: dict, name: str) -> float:
    currency = entry.get("currency")
    if currency != CURRENCY:
        raise common.FetchError(f"metalstack price {name!r} has currency {currency!r}, expected {CURRENCY!r}")

    unit = entry.get("unitLabel")
    if unit != UNIT_LABEL:
        raise common.FetchError(f"metalstack price {name!r} has unitLabel {unit!r}, expected {UNIT_LABEL!r}")

    # The JSON encoding omits zero values, so a missing amount means 0.
    amount = entry.get("unitAmountDecimal")
    if isinstance(amount, bool) or not isinstance(amount, (int, float)) or not math.isfinite(amount):
        raise common.FetchError(f"metalstack price {name!r} has unparseable unitAmountDecimal {amount!r}")

    # Upstream stores the hourly list price divided by 60 with nine decimals
    # (1.916666667 for 1.15 EUR/h); four decimals on the hourly recover it.
    hourly = round(amount * MINUTES_PER_HOUR / CENTS_PER_EUR, 4)
    if hourly <= 0:
        raise common.FetchError(f"metalstack price {name!r} is not positive: unitAmountDecimal {amount!r}")
    return hourly


def parse_prices(prices: list, specs: dict) -> tuple[list[dict[str, Any]], list[str]]:
    """Instances for the machine types in ``specs``, plus compute names it does not know."""
    hourly_by_type: dict[str, float] = {}
    unknown: set[str] = set()

    for entry in prices:
        if not isinstance(entry, dict):
            raise common.FetchError(f"metalstack price entry is not an object: {entry!r}")

        # Storage, network and control plane prices feed hand-maintained blocks.
        if entry.get("productType") != COMPUTE_PRODUCT_TYPE:
            continue

        name = entry.get("name", "")
        if not isinstance(name, str):
            raise common.FetchError(f"metalstack compute price has a non-string name: {name!r}")
        # The response carries compute prices without a name. Nothing but the
        # marketing description ties them to a machine type, so they are not used.
        if not name:
            continue

        machine_type = _machine_type(name)
        if machine_type not in specs:
            # Reported by name only; its price is not interpreted.
            unknown.add(machine_type)
            continue

        hourly = _hourly_eur(entry, name)
        if hourly_by_type.setdefault(machine_type, hourly) != hourly:
            raise common.FetchError(
                f"metalstack lists conflicting prices for {machine_type!r}: "
                f"{hourly_by_type[machine_type]} and {hourly} EUR/h"
            )

    # Map order, not response order: keeps the file's instance order stable.
    instances = []
    for machine_type, spec in specs.items():
        if machine_type not in hourly_by_type:
            continue
        hourly = hourly_by_type[machine_type]
        instances.append({
            "id": machine_type,
            "name": spec["name"],
            "vcpu": spec["vcpu"],
            "ram_gb": spec["ram_gb"],
            "disk_gb": spec["disk_gb"],
            "disk_type": spec["disk_type"],
            "price_hourly": hourly,
            "price_monthly": round(hourly * HOURS_PER_MONTH, 2),
            "currency": "EUR",
            "architecture": spec["architecture"],
            "location": spec["location"],
            "category": spec["category"],
            # metalstack.cloud sells these machines only as Kubernetes worker nodes
            "offer": "k8s-node",
            "type": spec["type"],
            "notes": spec["notes"],
        })

    return instances, sorted(unknown)


def fetch(ctx: common.Context) -> dict[str, Any]:
    data = ctx.http_post_json(API_URL, {})

    prices = data.get("prices") if isinstance(data, dict) else None
    if not isinstance(prices, list):
        raise common.FetchError("metalstack GetDefaultPrices response has no 'prices' list")
    if not prices:
        raise common.FetchError("metalstack GetDefaultPrices returned an empty 'prices' list")

    instances, unknown = parse_prices(prices, load_specs())

    if len(instances) < MIN_INSTANCES:
        raise common.FetchError(
            f"metalstack: only {len(instances)} known machine types priced upstream, "
            f"expected at least {MIN_INSTANCES}"
        )

    return {
        "provider": "metalstack",
        "fetched_at": common.now_iso(),
        "source": API_URL,
        "source_url": PRICE_PAGE_URL,
        "manual": False,
        "instances": instances,
        # Always set, even when empty: merge_price_file's shallow overlay
        # would otherwise never clear a stale list from a prior run.
        "unknown_plan_codes": unknown,
    }
