"""Webdock — public REST API (no authentication).

``GET /v1/profiles?locationId=dk`` lists every server profile Webdock sells in
its one datacentre, with CPU threads, RAM and disk (in MiB) and the monthly
price in EUR cents. Disk type, transfer allowance, category and the ids used in
prices/webdock.json are not in that response, so they come from
data/webdock_profiles.json, keyed by the profile slug.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from . import common
from .common import HOURS_PER_MONTH

LOCATION = "dk"
BASE_URL = f"https://api.webdock.io/v1/profiles?locationId={LOCATION}"
PROFILES_PATH = Path(__file__).parent / "data" / "webdock_profiles.json"

#: prices/webdock.json tracks three VPS plans. One retired plan still leaves a
#: publishable file for the plausibility gate to flag; fewer than this means
#: the catalog was reorganised (Webdock dates its slugs, e.g. "-2025").
MIN_INSTANCES = 2

#: ``platform`` -> CPU architecture. GET /v1/platforms names these two
#: "Intel Xeon" and "AMD Epyc" (Dec 2026); both are x86 families.
PLATFORM_ARCHITECTURE = {
    "intel_vps": "x86",
    "epyc_vps": "x86",
}

BYTES_PER_MIB = 2**20
BYTES_PER_GB = 10**9


def load_profile_map(path: Path = PROFILES_PATH) -> dict[str, Any]:
    return json.loads(path.read_text())


def _field(obj: Any, key: str, kind: type, where: str) -> Any:
    """Return ``obj[key]``, raising unless it is present and of type ``kind``."""
    if not isinstance(obj, dict) or key not in obj:
        raise common.FetchError(f"webdock {where}: missing key {key!r}")
    value = obj[key]
    # bool is a subclass of int; True must not pass as a price or thread count
    if not isinstance(value, kind) or isinstance(value, bool):
        raise common.FetchError(
            f"webdock {where}: {key!r} is {value!r}, expected {kind.__name__}"
        )
    return value


def mib_to_gb(mib: int, where: str) -> int:
    """Convert the API's MiB figure back to the decimal GB the plan is sold as.

    Webdock sizes plans in decimal GB and reports them rounded to whole MiB
    ("a requested 2 GB decimal profile is represented as approximately
    1907 MiB", API docs), so the exact GB value is never an integer. A figure
    further than one MiB from a whole GB is not a plan size we understand.
    """
    size_bytes = mib * BYTES_PER_MIB
    gb = round(size_bytes / BYTES_PER_GB)
    if gb < 1 or abs(size_bytes - gb * BYTES_PER_GB) >= BYTES_PER_MIB:
        raise common.FetchError(f"webdock {where}: {mib} MiB is not a whole number of GB")
    return gb


def monthly_price(profile: dict, where: str) -> float:
    """Monthly list price in EUR from the profile's base ``price`` object."""
    price = _field(profile, "price", dict, where)
    where = f"{where} price"

    currency = _field(price, "currency", str, where)
    if currency != "EUR":
        raise common.FetchError(f"webdock {where}: currency is {currency!r}, expected 'EUR'")
    unit = _field(price, "unit", str, where)
    if unit != "cent":
        raise common.FetchError(f"webdock {where}: unit is {unit!r}, expected 'cent'")
    # "prices" also carries a yearly amount; only the monthly base price is a
    # 1-month list price.
    period = _field(price, "billingPeriod", str, where)
    if period != "month":
        raise common.FetchError(f"webdock {where}: billingPeriod is {period!r}, expected 'month'")

    cents = _field(price, "amount", int, where)
    if cents <= 0:
        raise common.FetchError(f"webdock {where}: amount is {cents}, expected a positive number of cents")
    return round(cents / 100, 2)


def parse_profiles(profiles: Any, profile_map: dict[str, Any]) -> tuple[list[dict[str, Any]], list[str]]:
    """Turn the /profiles response into instances plus the slugs nobody has mapped yet."""
    if not isinstance(profiles, list):
        raise common.FetchError(
            f"webdock profiles response is a {type(profiles).__name__}, expected a list"
        )
    if not profiles:
        raise common.FetchError(f"webdock returned no profiles for location {LOCATION!r}")

    tracked = profile_map["profiles"]
    excluded = profile_map["excluded"]

    instances: list[dict[str, Any]] = []
    unknown: list[str] = []
    seen: set[str] = set()

    for index, profile in enumerate(profiles):
        slug = _field(profile, "slug", str, f"profile #{index}")
        if slug in seen:
            raise common.FetchError(f"webdock profile {slug!r} is listed twice")
        seen.add(slug)

        # No payload field separates the WordPress plans from the VPS plans:
        # wordpressManagementIncluded and includedServices are also set on the
        # tracked Pro plan. So the scope is the explicit slug lists in the map.
        if slug in excluded:
            continue
        if slug not in tracked:
            unknown.append(slug)
            continue

        where = f"profile {slug!r}"
        spec = tracked[slug]

        platform = _field(profile, "platform", str, where)
        if platform not in PLATFORM_ARCHITECTURE:
            raise common.FetchError(f"webdock {where}: unknown platform {platform!r}")

        # "cores" is 0 on the one-thread plans; threads is what Webdock sells as vCPU.
        threads = _field(_field(profile, "cpu", dict, where), "threads", int, f"{where} cpu")
        if threads < 1:
            raise common.FetchError(f"webdock {where} cpu: threads is {threads}, expected at least 1")

        monthly = monthly_price(profile, where)

        instances.append({
            "id": spec["id"],
            "name": _field(profile, "name", str, where),
            "vcpu": threads,
            "ram_gb": mib_to_gb(_field(profile, "ram", int, where), f"{where} ram"),
            "disk_gb": mib_to_gb(_field(profile, "disk", int, where), f"{where} disk"),
            "disk_type": spec["disk_type"],
            "price_hourly": round(monthly / HOURS_PER_MONTH, 4),
            "price_monthly": monthly,
            "currency": "EUR",
            "architecture": PLATFORM_ARCHITECTURE[platform],
            "location": LOCATION,
            "category": spec["category"],
            # network_bandwidth in the API is the port speed in Gbit/s, not the
            # monthly transfer allowance, so the allowance is hand-kept.
            "bandwidth_tb": spec["bandwidth_tb"],
        })

    instances.sort(key=lambda inst: (inst["price_monthly"], inst["id"]))
    return instances, sorted(unknown)


def fetch(ctx: common.Context) -> dict[str, Any]:
    instances, unknown = parse_profiles(ctx.http_get_json(BASE_URL), load_profile_map())

    if len(instances) < MIN_INSTANCES:
        raise common.FetchError(
            f"webdock: only {len(instances)} of the tracked VPS profiles found "
            f"(minimum {MIN_INSTANCES}); unmapped slugs upstream: {unknown or 'none'}"
        )

    return {
        "provider": "webdock",
        "fetched_at": common.now_iso(),
        "source": BASE_URL,
        "source_url": BASE_URL,
        "manual": False,
        "instances": instances,
        # Always set, even when empty: merge_price_file's shallow overlay
        # would otherwise never clear a stale list from a prior run.
        "unknown_plan_codes": unknown,
    }
