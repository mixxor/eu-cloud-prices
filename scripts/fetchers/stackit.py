"""STACKIT — public PIM catalog (no authentication)."""

from __future__ import annotations

import re
import sys
import time
import urllib.parse
from typing import Any

from . import common

BASE_URL = "https://pim.api.stackit.cloud/v3beta1/skus"
PAGE_SIZE = 100
#: Safety net: the API returns ~8 pages of 100 for eu01 (Oct 2026).
MAX_PAGES = 200
#: Seconds before asking again for a catalogue that came without instances
#: (seen once, 2026-12-12; it was complete again later).
EMPTY_RETRY_WAIT = 60
DEFAULT_REGION = "eu01"
LOCATION = "eu-de"

COMPUTE_PRODUCTS = frozenset({
    "Server",
    "GPU Server",
    "Confidential Server",
})

#: The PIM API reports GPU flavors only as ``"hardware": "GPU"``, so the host
#: CPU cannot be derived. Keyed by flavor family, carried over from the
#: previously hand-maintained price file.
GPU_HOST_HARDWARE = {
    "n1": "amd-gen1",
    "n2": "amd-gen2",
    "n3": "amd-gen2",
}


def _parse_category(title: str, flavor: str) -> str:
    """Map STACKIT SKU title / flavor prefix to valid schema category enum."""
    t = title.lower()
    if t.startswith("tiny server") or flavor.startswith("t"):
        return "burstable"
    if t.startswith("compute optimized") or flavor.startswith(("c", "s")):
        return "compute"
    if t.startswith("memory optimized") or flavor.startswith(("b", "m")):
        return "memory"
    if t.startswith("gpu server") or flavor.startswith("n"):
        return "gpu"
    return "general"


def _parse_hardware(hardware: str, flavor: str) -> str:
    """Derive hardware identifier matching historical conventions (vendor-genX)."""
    m = re.match(r"^[a-zA-Z]+([0-9]+)([a-zA-Z]*)", flavor)
    gen = f"-gen{m.group(1)}" if m else ""
    hw = (hardware or "").lower()
    if "intel" in hw:
        return f"intel{gen}"
    if "amd" in hw:
        return f"amd{gen}"
    if "arm" in hw:
        return f"arm{gen}"
    if "gpu" in hw:
        return GPU_HOST_HARDWARE.get(flavor.split(".", 1)[0], "unknown")
    return f"{hw}{gen}" if hw else "unknown"


def _parse_gpu_count(flavor: str) -> int | None:
    """Extract GPU count from flavor suffix (e.g. .g1 -> 1, .g2 -> 2)."""
    m = re.search(r"\.g([0-9]+)$", flavor)
    return int(m.group(1)) if m else None


def parse_skus(skus: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], float | None]:
    """Parse raw PIM SKU items into schema-conforming instances and K8s control plane cost."""
    instances = []
    seen_flavors: set[str] = set()
    k8s_cost: float | None = None

    # Most flavors are listed twice: a single-AZ SKU and a pricier metro
    # (``-m``, multi-AZ) variant. Prefer the single-AZ SKU; keep the metro one
    # only when no single-AZ SKU exists for that flavor.
    non_metro_flavors = {
        (s.get("productSpecificAttributes") or {}).get("flavor")
        for s in skus
        if not s.get("deprecated")
        and s.get("priceListVisibility", False)
        and not (s.get("productSpecificAttributes") or {}).get("metro", False)
    }

    for item in skus:
        if item.get("deprecated"):
            continue

        prod_name = item.get("product", {}).get("name")

        # Extract K8s Control Plane monthly cost
        if prod_name == "Kubernetes Engine":
            price_monthly = item.get("price", {}).get("monthly", {}).get("value")
            if price_monthly is not None:
                k8s_cost = round(float(price_monthly), 2)
            continue

        if prod_name not in COMPUTE_PRODUCTS:
            continue

        # Exclude internal / unlisted price list items unless already established
        if not item.get("priceListVisibility", False):
            continue

        attrs = item.get("productSpecificAttributes", {})
        flavor = attrs.get("flavor")
        if not flavor:
            continue

        if attrs.get("metro", False) and flavor in non_metro_flavors:
            continue

        if flavor in seen_flavors:
            continue
        seen_flavors.add(flavor)

        price = item.get("price", {})
        hourly = price.get("list", {}).get("value")
        monthly = price.get("monthly", {}).get("value")
        if hourly is None or monthly is None:
            continue

        raw_hw = attrs.get("hardware", "")
        architecture = "arm64" if raw_hw == "ARM" else "x86"
        overprov = bool(attrs.get("cpuOverprovisioning", False))

        instance: dict[str, Any] = {
            "id": flavor,
            "name": flavor.upper(),
            "vcpu": attrs.get("vCPU", 0),
            "ram_gb": attrs.get("ram", 0),
            "disk_gb": 0,
            "disk_type": "network",
            "price_hourly": round(float(hourly), 8),
            "price_monthly": round(float(monthly), 2),
            "currency": price.get("list", {}).get("currencyCode", "EUR"),
            "architecture": architecture,
            "location": LOCATION,
            "category": _parse_category(item.get("title", ""), flavor),
            "dedicated": not overprov,
            "overprovisioned": overprov,
            "hardware": _parse_hardware(raw_hw, flavor),
        }

        gpu_count = _parse_gpu_count(flavor)
        if gpu_count:
            instance["gpu_count"] = gpu_count

        instances.append(instance)

    instances.sort(key=lambda x: x["id"])
    return instances, k8s_cost


def _fetch_skus(ctx: common.Context, region: str) -> list[dict[str, Any]]:
    """All SKUs of ``region``, across all pages of the PIM v3beta1 endpoint."""
    all_skus: list[dict[str, Any]] = []
    cursor: str | None = None

    # Paging params are page_size/page_token. Since Oct 2026 the API silently
    # ignores the old limit/cursor and keeps returning page 1 (10 SKUs) with
    # the same nextCursor, so a repeated cursor is treated as an error rather
    # than looped on.
    for _ in range(MAX_PAGES):
        url = f"{BASE_URL}?page_size={PAGE_SIZE}&region={region}"
        if cursor:
            url += f"&page_token={urllib.parse.quote(cursor)}"

        data = ctx.http_get_json(url, headers={"Accept-Language": "en"})
        items = data.get("data", [])
        all_skus.extend(items)

        meta = data.get("meta", {})
        next_cursor = meta.get("nextCursor")
        if not meta.get("hasNextPage") or not next_cursor:
            break
        if next_cursor == cursor:
            raise common.FetchError("STACKIT PIM returned the same page cursor twice; paging parameters changed?")
        cursor = next_cursor
    else:
        raise common.FetchError(f"STACKIT PIM paging did not finish within {MAX_PAGES} pages")

    return all_skus


def fetch(ctx: common.Context, region: str = DEFAULT_REGION) -> dict[str, Any]:
    """Return the price file payload for ``region``."""
    skus = _fetch_skus(ctx, region)
    instances, k8s_cost = parse_skus(skus)
    if not instances:
        print(f"  STACKIT returned {len(skus)} SKUs, no instances; retrying in {EMPTY_RETRY_WAIT}s", file=sys.stderr)
        time.sleep(EMPTY_RETRY_WAIT)
        skus = _fetch_skus(ctx, region)
        instances, k8s_cost = parse_skus(skus)
    if not instances:
        raise common.FetchError(
            f"no STACKIT instance SKUs found for region {region} ({len(skus)} SKUs returned)"
        )

    payload: dict[str, Any] = {
        "provider": "stackit",
        "fetched_at": common.now_iso(),
        "source": BASE_URL,
        "source_url": BASE_URL,
        "manual": False,
        "instances": instances,
    }
    if k8s_cost is not None:
        payload["control_plane_cost"] = k8s_cost

    return payload
