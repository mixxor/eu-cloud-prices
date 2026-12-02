"""Exoscale — public portal pricing endpoint (no authentication).

``/api/pricing/opencompute`` returns one flat map per currency
(``chf`` / ``eur`` / ``usd``): price key -> hourly price as a decimal string.
Compute instances are the ``running_*`` keys. The endpoint carries prices
only, so vCPU, RAM, disk and every other non-price field come from
data/exoscale_flavors.json, keyed by the upstream price key.

A ``running_*`` key without a map entry (GPU families, sizes not tracked yet)
is reported in ``unknown_plan_codes``. A map entry whose key upstream no longer
lists is left out, as in the OVH fetcher: the instance then shows up as a
removed id in the price PR and in the plausibility gate. ``MIN_INSTANCES``
turns a loss too large to be a retired flavor into a failed fetch.
"""

from __future__ import annotations

import json
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from pathlib import Path
from typing import Any

from . import common
from .common import HOURS_PER_MONTH

BASE_URL = "https://portal.exoscale.com/api/pricing/opencompute"
SPECS_PATH = Path(__file__).parent / "data" / "exoscale_flavors.json"

#: Top-level key of the price map to read, and the currency it is published as.
CURRENCY_KEY = "eur"
CURRENCY = "EUR"

#: Hourly instance prices. Every other key (volume, traffic, eip_address,
#: network_load_balancer, snapshot, template, ...) prices another product.
INSTANCE_PREFIX = "running_"

#: The spec map tracks 23 instance types (Dec 2026). Below 18 the plausibility
#: gate would hard-fail the instance count anyway (>20 % drop), and a loss
#: that size means the key scheme changed, not that a flavor was retired.
MIN_INSTANCES = 18

_CENT = Decimal("0.01")


def load_specs(path: Path = SPECS_PATH) -> dict:
    return json.loads(path.read_text())


def _hourly_price(key: str, raw: Any) -> Decimal:
    if not isinstance(raw, str):
        raise common.FetchError(
            f"Exoscale price for {key!r} is {type(raw).__name__} {raw!r}, expected a decimal string"
        )
    try:
        value = Decimal(raw)
    except InvalidOperation as exc:
        raise common.FetchError(f"Exoscale price for {key!r} is not a number: {raw!r}") from exc
    if not value.is_finite() or value <= 0:
        raise common.FetchError(f"Exoscale price for {key!r} is not a positive amount: {raw!r}")
    return value


def parse_prices(prices: dict[str, Any], specs: dict[str, dict]) -> tuple[list[dict], list[str]]:
    """Instances for the price keys the spec map knows, plus the ``running_*`` keys it does not.

    Instances keep the order of the spec map, which is the order of the price file.
    """
    instances = []
    for key, spec in specs.items():
        if key not in prices:
            continue
        hourly = _hourly_price(key, prices[key])
        # Monthly from the unrounded hourly rate, in Decimal: binary floats
        # would round an exact half-cent the wrong way.
        monthly = (hourly * HOURS_PER_MONTH).quantize(_CENT, rounding=ROUND_HALF_UP)
        instances.append({
            "id": spec["id"],
            "name": spec["name"],
            "vcpu": spec["vcpu"],
            "ram_gb": spec["ram_gb"],
            "disk_gb": spec["disk_gb"],
            "disk_type": spec["disk_type"],
            # Upstream publishes 8 decimals; kept as is, not cut to 4.
            "price_hourly": round(float(hourly), 8),
            "price_monthly": float(monthly),
            "currency": CURRENCY,
            "architecture": spec["architecture"],
            "location": spec["location"],
            "category": spec["category"],
        })

    unknown = sorted(k for k in prices if k.startswith(INSTANCE_PREFIX) and k not in specs)
    return instances, unknown


def fetch(ctx: common.Context) -> dict[str, Any]:
    data = ctx.http_get_json(BASE_URL)
    if not isinstance(data, dict):
        raise common.FetchError(
            f"Exoscale pricing response is {type(data).__name__}, expected an object keyed by currency"
        )

    prices = data.get(CURRENCY_KEY)
    if not isinstance(prices, dict) or not prices:
        raise common.FetchError(
            f"Exoscale pricing response has no {CURRENCY_KEY!r} price map (top-level keys: {sorted(data)})"
        )

    specs = load_specs()
    instances, unknown = parse_prices(prices, specs)

    if len(instances) < MIN_INSTANCES:
        missing = sorted(k for k in specs if k not in prices)
        raise common.FetchError(
            f"only {len(instances)} of {len(specs)} mapped Exoscale instance types are priced upstream "
            f"(minimum {MIN_INSTANCES}); missing keys: {missing}"
        )

    return {
        "provider": "exoscale",
        "fetched_at": common.now_iso(),
        "source": BASE_URL,
        "source_url": BASE_URL,
        "manual": False,
        "instances": instances,
        # Always set, even when empty: merge_price_file's shallow overlay
        # would otherwise never clear a stale list from a prior run.
        "unknown_plan_codes": unknown,
    }
