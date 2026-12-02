"""NETWAYS Web Services (NWS) — public flavor price list (no authentication).

``/prices/vms`` is the JSON behind the "Virtual machines" tables on
https://nws.netways.de/en/prices: one row per OpenStack flavor with vCPU, RAM
(MB), local disk (GB), the hourly rate and, for GPU flavors, the card. Prices
are EUR net ("All prices listed are net prices, plus sales tax").

The rows carry no range name, category, CPU model, disk type or GPU count.
Those are facts about a flavor family (the prefix before the dot, which NWS
documents as the server class), so they come from the tables below. A flavor
whose family or size is not in them is reported in ``unknown_plan_codes``.
"""

from __future__ import annotations

import math
from typing import Any

from . import common
from .common import HOURS_PER_MONTH

VMS_URL = "https://my.nws.netways.de/prices/vms"
PRICE_PAGE_URL = "https://nws.netways.de/en/prices"

#: The endpoint has no currency field; the price page it feeds is EUR, net.
CURRENCY = "EUR"

#: The price list is not per site. The hand-maintained file recorded nbg4
#: (providers.json lists nbg3 and nbg4).
LOCATION = "nbg4"

#: Carried over from the previously hand-maintained price file. NWS does not
#: publish the host CPU on its price page or in its flavor reference.
CPU_TYPE = "AMD EPYC™ 9355 (3.55 GHz)"

#: /prices/resources bills the local disk as "Local NVME" (p1, d1) or
#: "Local NVME/SSD" (s1, s2, g1-g3); the file records nvme throughout.
DISK_TYPE = "nvme"
ARCHITECTURE = "x86"

#: Flavor family -> the attributes the endpoint does not publish. Order is the
#: order of prices/nws.json. ``range`` and ``category`` keep the wording of the
#: hand-maintained file (NWS' own docs call s2 "Storage Optimized" and d1
#: "Dedicated vCPU"); d1 is the only family with unshared vCPUs.
FAMILIES: dict[str, dict[str, str]] = {
    "s1": {"range": "General Purpose", "category": "compute"},
    "s2": {"range": "General Purpose Storage+", "category": "compute"},
    "p1": {"range": "Performance Optimized", "category": "compute"},
    "d1": {"range": "Dedicated", "category": "dedicated"},
}

GPU_RANGE = "GPU Accelerated"

#: GPU family -> card. ``upstream_gpu`` is the endpoint's own label for the
#: family; a row whose label differs is not published, because ``gpu`` would
#: then name the wrong card. The endpoint has no GPU count: ``gpu_count`` lists
#: it per size, only for the sizes it was verified for (flavor hourly rate minus
#: its vCPU/RAM/disk unit prices from /prices/resources = exactly one
#: ``gpu_<family>`` unit, Dec 2026). A new size is reported, not assumed.
GPU_FAMILIES: dict[str, dict[str, Any]] = {
    "g1": {
        "gpu": "NVIDIA A10",
        "upstream_gpu": "A10",
        "gpu_count": {"large": 1, "xlarge": 1, "xxlarge": 1},
    },
    "g2": {
        "gpu": "NVIDIA A40",
        "upstream_gpu": "A40",
        "gpu_count": {"large": 1, "xlarge": 1, "xxlarge": 1},
    },
    "g3": {
        "gpu": "NVIDIA Blackwell RTX 6000",
        "upstream_gpu": "RTX 6000 Blackwell Server Edition",
        "gpu_count": {"xxlarge": 1},
    },
}

#: Flavor size suffix -> the label used in instance names, smallest first.
SIZE_LABELS: dict[str, str] = {
    "small": "Small",
    "medium": "Medium",
    "large": "Large",
    "xlarge": "xLarge",
    "xxlarge": "xxLarge",
    "xxxlarge": "xxxLarge",
}

#: Upstream's ``month`` is ``hour`` x 720 and is not published (the dataset
#: uses 730). It is still read as a unit check: if it stops being roughly a
#: month of ``hour``, one of the two fields changed meaning.
UPSTREAM_MONTH_HOURS = (715, 745)

#: 23 instances and 7 GPU instances in Dec 2026. Fewer than these means the
#: endpoint or the family naming changed, not that NWS dropped a third of its
#: flavors. The plausibility gate does not look at gpu_instances at all.
MIN_INSTANCES = 15
MIN_GPU_INSTANCES = 4

MB_PER_GB = 1024


def _whole(row: dict, key: str, flavor: str, minimum: int) -> int:
    value = row.get(key)
    if (
        isinstance(value, bool)
        or not isinstance(value, (int, float))
        or not math.isfinite(value)
        or value != int(value)
    ):
        raise common.FetchError(f"NWS flavor {flavor!r}: {key!r} is not a whole number: {value!r}")
    if value < minimum:
        raise common.FetchError(f"NWS flavor {flavor!r}: {key!r} is below {minimum}: {value!r}")
    return int(value)


def _price(row: dict, key: str, flavor: str) -> float:
    value = row.get(key)
    if isinstance(value, bool) or not isinstance(value, (int, float, str)):
        raise common.FetchError(f"NWS flavor {flavor!r}: {key!r} is not a price: {value!r}")
    try:
        price = float(value)
    except ValueError:
        raise common.FetchError(f"NWS flavor {flavor!r}: {key!r} is not a price: {value!r}") from None
    if not math.isfinite(price) or price <= 0:
        raise common.FetchError(f"NWS flavor {flavor!r}: {key!r} is not a positive price: {value!r}")
    return price


def _specs(row: dict, flavor: str) -> dict[str, Any]:
    """Validated vcpu / ram_gb / disk_gb / hourly rate of one upstream row."""
    for key in ("vcpu", "ram", "disk", "hour", "month"):
        if key not in row:
            raise common.FetchError(f"NWS flavor {flavor!r} has no {key!r}")

    ram_mb = _whole(row, "ram", flavor, 1)
    hourly = _price(row, "hour", flavor)
    hours = _price(row, "month", flavor) / hourly
    low, high = UPSTREAM_MONTH_HOURS
    if not low <= hours <= high:
        raise common.FetchError(
            f"NWS flavor {flavor!r}: 'month' is {hours:.1f} x 'hour', expected about 720; "
            "the price fields changed meaning"
        )

    return {
        "vcpu": _whole(row, "vcpu", flavor, 1),
        "ram_gb": ram_mb // MB_PER_GB if ram_mb % MB_PER_GB == 0 else round(ram_mb / MB_PER_GB, 3),
        "disk_gb": _whole(row, "disk", flavor, 0),
        "hourly": hourly,
    }


def parse_flavors(rows: Any) -> tuple[list[dict], list[dict], list[str]]:
    """Split the upstream rows into (instances, gpu_instances, unknown flavor names)."""
    if not isinstance(rows, list):
        raise common.FetchError(f"NWS price list is not a JSON array but {type(rows).__name__}")
    if not rows:
        raise common.FetchError("NWS price list is empty")

    sizes = list(SIZE_LABELS)
    instances: list[tuple[tuple[int, int], dict]] = []
    gpu_instances: list[tuple[tuple[int, int], dict]] = []
    unknown: list[str] = []
    seen: set[str] = set()

    for row in rows:
        if not isinstance(row, dict):
            raise common.FetchError(f"NWS price list row is not an object: {row!r}")
        flavor = row.get("name")
        if not isinstance(flavor, str) or not flavor:
            raise common.FetchError(f"NWS price list row has no flavor name: {row!r}")
        if flavor in seen:
            raise common.FetchError(f"NWS price list has flavor {flavor!r} twice")
        seen.add(flavor)

        family, _, size = flavor.partition(".")
        if size not in SIZE_LABELS or (family not in FAMILIES and family not in GPU_FAMILIES):
            unknown.append(flavor)
            continue

        name_suffix = SIZE_LABELS[size]

        if family in GPU_FAMILIES:
            gpu = GPU_FAMILIES[family]
            if row.get("gpu") != gpu["upstream_gpu"] or size not in gpu["gpu_count"]:
                unknown.append(flavor)
                continue
            specs = _specs(row, flavor)
            order = (list(GPU_FAMILIES).index(family), sizes.index(size))
            gpu_instances.append((order, {
                "id": flavor,
                "name": f"{GPU_RANGE} {name_suffix}",
                "vcpu": specs["vcpu"],
                "ram_gb": specs["ram_gb"],
                "disk_gb": specs["disk_gb"],
                "gpu_count": gpu["gpu_count"][size],
                "gpu": gpu["gpu"],
                "price_monthly": round(specs["hourly"] * HOURS_PER_MONTH, 2),
                "currency": CURRENCY,
            }))
            continue

        # A GPU on a family the table knows as CPU-only: the table is stale.
        if "gpu" in row:
            unknown.append(flavor)
            continue

        attrs = FAMILIES[family]
        specs = _specs(row, flavor)
        order = (list(FAMILIES).index(family), sizes.index(size))
        instances.append((order, {
            "id": flavor,
            "name": f"{attrs['range']} {name_suffix}",
            "vcpu": specs["vcpu"],
            "ram_gb": specs["ram_gb"],
            "disk_gb": specs["disk_gb"],
            "disk_type": DISK_TYPE,
            "price_hourly": round(specs["hourly"], 6),
            "price_monthly": round(specs["hourly"] * HOURS_PER_MONTH, 2),
            "currency": CURRENCY,
            "architecture": ARCHITECTURE,
            "category": attrs["category"],
            "range": attrs["range"],
            "cpu_type": CPU_TYPE,
            "location": LOCATION,
        }))

    return (
        [inst for _, inst in sorted(instances, key=lambda pair: pair[0])],
        [inst for _, inst in sorted(gpu_instances, key=lambda pair: pair[0])],
        sorted(unknown),
    )


def fetch(ctx: common.Context) -> dict[str, Any]:
    instances, gpu_instances, unknown = parse_flavors(ctx.http_get_json(VMS_URL))

    if len(instances) < MIN_INSTANCES:
        raise common.FetchError(
            f"NWS price list yielded {len(instances)} instances, expected at least {MIN_INSTANCES}; "
            f"unrecognised flavors: {unknown}"
        )
    # gpu_instances replaces the file's list wholesale, so a short list would
    # silently delete GPU flavors.
    if len(gpu_instances) < MIN_GPU_INSTANCES:
        raise common.FetchError(
            f"NWS price list yielded {len(gpu_instances)} GPU instances, expected at least "
            f"{MIN_GPU_INSTANCES}; unrecognised flavors: {unknown}"
        )

    return {
        "provider": "nws",
        "fetched_at": common.now_iso(),
        "source": VMS_URL,
        "source_url": PRICE_PAGE_URL,
        "manual": False,
        "instances": instances,
        "gpu_instances": gpu_instances,
        # Always set, even when empty: the merge is a shallow overlay and would
        # otherwise never clear a stale list from a prior run.
        "unknown_plan_codes": unknown,
    }
