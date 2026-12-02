"""T Cloud Public (formerly Open Telekom Cloud) — public price API (no authentication).

The API behind the price calculator returns one row per flavor and operating
system. This fetcher keeps the pay-per-use "Open Linux" rows of region eu-de
for the current ECS generation (s9, c9, m9) and for the GPU-accelerated
flavors. vCPU, RAM, hourly price and the GPU count/model are read from the
rows; category, range label and CPU description are not in the API and come
from the tables below. Reserved-term columns (R12, R24, ...) are ignored.
"""

from __future__ import annotations

import re
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

from . import common
from .common import HOURS_PER_MONTH

BASE_URL = "https://calculator.otc-service.com/en/open-telekom-price-api/"
SOURCE = "calculator.otc-service.com/en/open-telekom-price-api (official T Cloud Public price API)"
SOURCE_URL = f"{BASE_URL}?serviceName=ecs&region=eu-de"

REGION = "eu-de"
OS_UNIT = "Open Linux"
GPU_SERVICE = "gpu"
#: Price-API services queried, in the order their flavors appear in the price
#: file. Without ``serviceName`` the API returns ~6100 rows over 13 pages.
SERVICES = ("ecs", "ecsnoc", "memo", GPU_SERVICE)
#: Safety net: each service is one page of up to 500 rows (Dec 2026).
MAX_PAGES = 10

#: Fewer flavors than this means the API changed shape, not that T Cloud
#: stopped selling two thirds of its range (Dec 2026: 47 ECS, 33 GPU).
MIN_INSTANCES = 30
MIN_GPU_INSTANCES = 20

#: Tracked ECS families (API ``serviceType``) -> schema category. This is the
#: 9th ECS generation; c9 is the dedicated-vCPU family that T Cloud lists under
#: "compute optimized".
ECS_FAMILIES = {
    "s9": "general",
    "c9": "dedicated",
    "m9": "memory",
}

#: Tracked GPU families with whole passthrough GPUs.
GPU_FAMILIES = frozenset({"p2v", "p2s", "p3", "g6", "pi2", "pi5e", "g7", "p5s", "p5e"})

#: Families the price file deliberately leaves out: older ECS generations
#: still sold (s2, s3, s7n, c4, c4ne, c7n, m4, m7n), bare-metal c7t and the
#: fractional-vGPU family g7v. Any other family is reported in
#: ``unknown_plan_codes`` so a new generation gets reviewed instead of ignored.
EXCLUDED_FAMILIES = frozenset({"s2", "s3", "s7n", "c4", "c4ne", "c7n", "c7t", "m4", "m7n", "g7v"})

#: Not in the API. All three tracked ECS families run on the same CPU
#: generation according to the T Cloud release notes.
CPU_TYPE = "6th Gen Intel Xeon Scalable (per T Cloud release notes)"
#: Not in the API. Every tracked family (ECS and GPU) is an Intel x86 flavor.
ARCHITECTURE = "x86"

#: API ``productCategory`` -> the range label used in the price file.
RANGES = {
    "General Purpose vCPU:RAM 1:1 s9.*.1": "General Purpose s9 (1:1)",
    "General Purpose vCPU:RAM 1:2 s9.*.2": "General Purpose s9 (1:2)",
    "General Purpose vCPU:RAM 1:4 s9.*.4": "General Purpose s9 (1:4)",
    "Ded. General Purp. c9.*.2": "Dedicated General Purpose c9 (1:2)",
    "Ded. General Purp. c9.*.4": "Dedicated General Purpose c9 (1:4)",
    "Memory-optim. m9.*.8": "Memory-optimized m9 (1:8)",
}

#: GPU rows name the model without vendor in ``storageType`` ("V100") and the
#: count in ``additionalText`` ("2 x V100 GPU"). Model -> name in the price file.
GPU_MODELS = {
    "V100": "NVIDIA V100",
    "A100": "NVIDIA A100",
    "T4": "NVIDIA T4",
    "L4": "NVIDIA L4",
    "A40": "NVIDIA A40",
    "H100": "NVIDIA H100",
    "H100 NVL": "NVIDIA H100 NVL",
}

# "0.051175 EUR"; the API writes thousands separators ("4,050.000000 EUR").
_PRICE_RE = re.compile(r"^((?:\d{1,3}(?:,\d{3})+|\d+)\.\d+) EUR$")
_RAM_RE = re.compile(r"^(\d+(?:\.\d+)?) GiB$")
_VCPU_RE = re.compile(r"^[1-9]\d*$")
# "1 x V100 GPU", "2 x H100 NVL"; fractional shares ("1/6 x A40 GPU") do not match.
_GPU_RE = re.compile(r"^([1-9]\d*) x (.+?)(?: GPU)?$")


def _field(row: dict[str, Any], key: str) -> Any:
    try:
        return row[key]
    except KeyError:
        raise common.FetchError(f"T Cloud price row {row.get('id')!r} has no field {key!r}") from None


def _hourly_price(row: dict[str, Any]) -> Decimal:
    flavor = _field(row, "opiFlavour")
    currency = _field(row, "currency")
    if currency != "EUR":
        raise common.FetchError(f"T Cloud flavor {flavor}: unknown currency {currency!r}")
    unit = _field(row, "unit")
    if unit != "h":
        raise common.FetchError(f"T Cloud flavor {flavor}: price unit is {unit!r}, expected 'h'")
    amount = _field(row, "priceAmount")
    match = _PRICE_RE.match(amount) if isinstance(amount, str) else None
    if not match:
        raise common.FetchError(f"T Cloud flavor {flavor}: unparseable price {amount!r}")
    hourly = Decimal(match.group(1).replace(",", ""))
    if hourly <= 0:
        raise common.FetchError(f"T Cloud flavor {flavor}: price is {amount!r}")
    return hourly


def _number(text: str) -> int | float:
    value = float(text)
    return int(value) if value.is_integer() else value


def _specs(row: dict[str, Any]) -> tuple[int, int | float] | None:
    """vCPU and RAM as the row states them, or None if it does not."""
    vcpu = _field(row, "vCpu")
    ram = _field(row, "ram")
    if not isinstance(vcpu, str) or not _VCPU_RE.match(vcpu):
        return None
    match = _RAM_RE.match(ram) if isinstance(ram, str) else None
    if not match:
        return None
    return int(vcpu), _number(match.group(1))


def _gpu(row: dict[str, Any]) -> tuple[str, int] | None:
    """GPU name and count, or None unless both GPU fields agree on a known model."""
    model = _field(row, "storageType")
    text = _field(row, "additionalText")
    match = _GPU_RE.match(text) if isinstance(text, str) else None
    if not match or match.group(2) != model or model not in GPU_MODELS:
        return None
    return GPU_MODELS[model], int(match.group(1))


def parse_rows(service: str, rows: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], list[str]]:
    """Turn one service's rows into price-file entries plus flavors needing review.

    Rows of the ``gpu`` service become ``gpu_instances`` entries, all others
    ``instances`` entries. A flavor is reported instead of published when it
    belongs to a family this module does not know or lacks a spec.
    """
    is_gpu = service == GPU_SERVICE
    families = GPU_FAMILIES if is_gpu else ECS_FAMILIES
    entries: list[dict[str, Any]] = []
    unknown: list[str] = []
    seen: set[str] = set()

    for row in rows:
        if not isinstance(row, dict):
            raise common.FetchError(f"T Cloud service {service}: row is not an object")

        # eu-nl prices older families differently; a response mixing regions
        # would let either price win.
        region = _field(row, "region")
        if region != REGION:
            raise common.FetchError(
                f"T Cloud service {service}: row {row.get('id')!r} is for region {region!r}, not {REGION}"
            )

        # One row per OS; the others carry a licence surcharge. EVS volume
        # rows have the OS unit "Standard".
        if _field(row, "osUnit") != OS_UNIT:
            continue

        family = _field(row, "serviceType")
        if family in EXCLUDED_FAMILIES:
            continue

        flavor = _field(row, "opiFlavour")
        product_id = _field(row, "id")
        if not isinstance(flavor, str) or not flavor:
            raise common.FetchError(f"T Cloud service {service}: row {product_id!r} has no flavor name")

        if family not in families:
            unknown.append(flavor)
            continue

        if flavor in seen:
            raise common.FetchError(f"T Cloud flavor {flavor} is listed twice for {OS_UNIT} in {REGION}")
        seen.add(flavor)

        hourly = _hourly_price(row)
        monthly = (hourly * HOURS_PER_MONTH).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)

        specs = _specs(row)
        gpu = _gpu(row) if is_gpu else None
        range_label = None if is_gpu else RANGES.get(_field(row, "productCategory"))
        if specs is None or (gpu is None if is_gpu else range_label is None):
            unknown.append(flavor)
            continue

        # Key order follows the existing price file.
        entry: dict[str, Any] = {"id": flavor, "name": flavor, "vcpu": specs[0], "ram_gb": specs[1]}
        if gpu is not None:
            entry["gpu"], entry["gpu_count"] = gpu
        else:
            # No local disk: the system disk is an EVS volume billed separately.
            entry["disk_gb"] = 0
            entry["disk_type"] = "block-storage-required"
        entry["price_hourly"] = float(hourly)
        entry["price_monthly"] = float(monthly)
        entry["currency"] = "EUR"
        entry["architecture"] = ARCHITECTURE
        entry["location"] = REGION
        if gpu is not None:
            entry["category"] = "gpu"
        else:
            entry["category"] = ECS_FAMILIES[family]
            entry["range"] = range_label
            entry["cpu_type"] = CPU_TYPE
        entry["product_id"] = product_id

        entries.append(entry)

    return entries, unknown


def fetch_service(ctx: common.Context, service: str) -> list[dict[str, Any]]:
    """Return every row of one price-API service for REGION, following the paging."""
    rows: list[dict[str, Any]] = []
    offset = 0
    total = 0

    for page in range(1, MAX_PAGES + 1):
        url = f"{BASE_URL}?serviceName={service}&region={REGION}&limitFrom={offset}"
        data = ctx.http_get_json(url)

        response = data.get("response") if isinstance(data, dict) else None
        if not isinstance(response, dict):
            raise common.FetchError(f"T Cloud service {service}: no 'response' object in the API answer")
        if response.get("code") != "Success":
            raise common.FetchError(
                f"T Cloud service {service}: API answered {response.get('code')!r}: {response.get('message')!r}"
            )

        stats = response.get("stats")
        try:
            total = int(stats["count"])
            per_page = int(stats["recordsPerPage"])
            max_pages = int(stats["maxPages"])
            current = int(stats["currentPage"])
        except (KeyError, TypeError, ValueError) as exc:
            raise common.FetchError(f"T Cloud service {service}: unusable paging stats ({exc!r})") from exc

        # limitFrom is a row offset. If the API stops honouring it, it would
        # serve page 1 again and again.
        if current != page:
            raise common.FetchError(
                f"T Cloud service {service}: asked for page {page}, got page {current}; paging parameter changed?"
            )

        result = response.get("result")
        page_rows = result.get(service) if isinstance(result, dict) else None
        if not isinstance(page_rows, list) or not page_rows:
            raise common.FetchError(f"T Cloud service {service}: page {page} has no rows")
        rows.extend(page_rows)

        if current >= max_pages:
            break
        offset += per_page
    else:
        raise common.FetchError(f"T Cloud service {service}: paging did not finish within {MAX_PAGES} pages")

    if len(rows) != total:
        raise common.FetchError(f"T Cloud service {service}: got {len(rows)} rows, API reports {total}")
    return rows


def fetch(ctx: common.Context) -> dict[str, Any]:
    instances: list[dict[str, Any]] = []
    gpu_instances: list[dict[str, Any]] = []
    unknown: set[str] = set()

    for service in SERVICES:
        entries, service_unknown = parse_rows(service, fetch_service(ctx, service))
        # per-service check: three services answering must not hide a fourth
        # whose tracked families vanished or were renamed.
        if not entries:
            raise common.FetchError(f"T Cloud service {service}: no tracked {OS_UNIT} flavor for {REGION}")
        (gpu_instances if service == GPU_SERVICE else instances).extend(entries)
        unknown.update(service_unknown)

    if len(instances) < MIN_INSTANCES:
        raise common.FetchError(f"only {len(instances)} T Cloud ECS flavors found, expected at least {MIN_INSTANCES}")
    if len(gpu_instances) < MIN_GPU_INSTANCES:
        raise common.FetchError(
            f"only {len(gpu_instances)} T Cloud GPU flavors found, expected at least {MIN_GPU_INSTANCES}"
        )

    ids = [entry["id"] for entry in instances + gpu_instances]
    duplicates = sorted({i for i in ids if ids.count(i) > 1})
    if duplicates:
        raise common.FetchError(f"T Cloud flavors listed by more than one service: {duplicates}")

    return {
        "provider": "tcloud",
        "fetched_at": common.now_iso(),
        "source": SOURCE,
        "source_url": SOURCE_URL,
        "manual": False,
        "instances": instances,
        "gpu_instances": gpu_instances,
        "unknown_plan_codes": sorted(unknown),
    }
