"""Verda (formerly DataCrunch) — public instance-type API (no authentication).

``GET /v1/instance-types`` lists every instance type with its specs and, per
location, its on-demand and spot list price. With ``currency=eur`` the prices
are Verda's own EUR list, the figures verda.com/pricing shows, so nothing is
converted here; a second request with ``currency=usd`` supplies
``price_usd_hourly``. Prices are strings ("13.91") and exclude VAT.
"""

from __future__ import annotations

import math
from typing import Any

from . import common
from .common import HOURS_PER_MONTH

BASE_URL = "https://api.verda.com/v1/instance-types"
EUR_URL = f"{BASE_URL}?currency=eur"
USD_URL = f"{BASE_URL}?currency=usd"

#: FIN-01, FIN-02 and FIN-03 are all in Helsinki; the price file has one label for them.
LOCATION = "fi-hel"

#: The location whose price is published. Since Nov 2026 a type can carry its
#: own price per location (us-southwest-1 is dearer for GB300 and B300, FIN-02
#: cheaper for L40S) and the top-level ``price_per_hour`` is deprecated in
#: favour of ``location_prices``. FIN-01 holds the default list price, the one
#: verda.com/pricing displays.
LOCATION_CODE = "FIN-01"

#: Verda tags its confidential-computing variants (``*.CC``, models "B200 CC",
#: "CPU Node CC", ...) with this ``best_for`` entry. They are a separate,
#: dearer product on attested hardware that the price file does not track.
CONFIDENTIAL_TAG = "Confidential Computing"

#: Tracked GPU families, keyed by the API's ``model``. The API has no
#: architecture field and names the host CPU for hardly any GPU type, so the
#: architecture is kept here, carried over from the hand-maintained price file.
#: GB300 is the exception: that file said x86, but Verda's GB300 trays run on
#: NVIDIA Grace CPUs (https://verda.com/gb300), which are Arm.
GPU_ARCHITECTURES = {
    "GB300": "arm64",
    "B300": "x86",
    "B200": "x86",
    "H200": "x86",
    "H100": "x86",
    "A100 80GB": "x86",
    "A100 40GB": "x86",
    "Tesla V100": "x86",
    "RTX PRO 6000": "x86",
    "L40S": "x86",
    "RTX 6000 Ada": "x86",
    "RTX A6000": "x86",
}

#: Tracked CPU families: the API's ``model`` -> ``range`` as the price file names it.
CPU_RANGES = {
    "CPU Node Turin": "CPU Node Turin",
    "CPU Node": "CPU Node (AMD Rome+)",
}

#: ``cpu.model`` of the CPU families -> ``cpu_type`` as the price file spells
#: it, and the architecture that follows from it (all AMD EPYC so far). A CPU
#: type on a processor not listed here is reported, not published.
CPU_MODELS = {
    "AMD EPYC Turin 9655 96-Core": ("AMD EPYC Turin 9655", "x86"),
    "AMD EPYC Rome or Milan 7B12/3/4 64-Core": ("AMD EPYC Rome or Milan 7B12/7B13/7B14", "x86"),
    "AMD EPYC Genoa 9654 96-Core": ("AMD EPYC Genoa 9654", "x86"),
}

#: ``storage.description`` of a type without a disk of its own: it boots from
#: a block volume that is billed per GiB, hence ``disk_gb`` 0.
STORAGE_DYNAMIC = "dynamic"

#: The V100 types list a fixed size instead ("225GB NVME"). Verda's CLI docs
#: deploy them with an OS volume like every other type and the price file has
#: always recorded ``disk_gb`` 0 for them, so that stays. Any other family that
#: starts listing a fixed size is reported instead of published with 0.
FIXED_STORAGE_MODELS = frozenset({"Tesla V100"})

#: The price file holds 18 CPU and 46 GPU types (Dec 2026). Far fewer means the
#: API changed shape, not that Verda withdrew two thirds of its catalogue.
MIN_INSTANCES = 12
MIN_GPU_INSTANCES = 30


def _field(item: dict, *path: str) -> Any:
    value: Any = item
    for key in path:
        if not isinstance(value, dict) or key not in value:
            raise common.FetchError(f"verda: {item.get('instance_type')} has no {'.'.join(path)}")
        value = value[key]
    return value


def _positive(item: dict, *path: str, integer: bool = True) -> int | float:
    value = _field(item, *path)
    kinds = int if integer else (int, float)
    if isinstance(value, bool) or not isinstance(value, kinds) or value <= 0:
        raise common.FetchError(
            f"verda: {item.get('instance_type')} {'.'.join(path)} is {value!r}, not a positive number"
        )
    return value


def _price(text: Any, what: str) -> float:
    try:
        value = float(text) if isinstance(text, str) else math.nan
    except ValueError:
        value = math.nan
    if not math.isfinite(value) or value <= 0:
        raise common.FetchError(f"verda: {what} is {text!r}, not a positive price")
    return value


def _location_prices(item: dict) -> tuple[float, float]:
    """On-demand and spot hourly price of ``item`` in ``LOCATION_CODE``."""
    name = item.get("instance_type")
    rows = _field(item, "location_prices")
    if not isinstance(rows, list):
        raise common.FetchError(f"verda: {name} location_prices is not a list")

    matches = [r for r in rows if isinstance(r, dict) and r.get("location_code") == LOCATION_CODE]
    if len(matches) != 1:
        raise common.FetchError(
            f"verda: {name} has {len(matches)} location_prices entries for {LOCATION_CODE}, expected 1"
        )

    row = matches[0]
    for key in ("price_per_hour", "spot_price"):
        if key not in row:
            raise common.FetchError(f"verda: {name} has no {key} in {LOCATION_CODE}")
    return (
        _price(row["price_per_hour"], f"{name} price_per_hour in {LOCATION_CODE}"),
        _price(row["spot_price"], f"{name} spot_price in {LOCATION_CODE}"),
    )


def _index(payload: Any, currency: str) -> dict[str, dict]:
    """Instance types by name, after checking the response is the expected list in ``currency``."""
    if not isinstance(payload, list) or not payload:
        raise common.FetchError(f"verda: the {currency} response is not a non-empty list of instance types")

    by_type: dict[str, dict] = {}
    for item in payload:
        name = item.get("instance_type") if isinstance(item, dict) else None
        if not isinstance(name, str) or not name:
            raise common.FetchError(f"verda: the {currency} response has an entry without instance_type")
        if item.get("currency") != currency:
            raise common.FetchError(
                f"verda: {name} is priced in {item.get('currency')!r}, expected {currency!r}"
            )
        if name in by_type:
            raise common.FetchError(f"verda: {name} is listed twice in the {currency} response")
        by_type[name] = item
    return by_type


def _text(item: dict, key: str) -> str:
    value = _field(item, key)
    if not isinstance(value, str) or not value:
        raise common.FetchError(f"verda: {item.get('instance_type')} {key} is {value!r}, not a name")
    return value


def _hand_kept(item: dict) -> dict | None:
    """The fields the API does not carry, or None for a type that needs review first."""
    model = _text(item, "model")
    gpus = _field(item, "gpu", "number_of_gpus")

    if _field(item, "storage", "description") != STORAGE_DYNAMIC and model not in FIXED_STORAGE_MODELS:
        return None

    if model in GPU_ARCHITECTURES and gpus != 0:
        return {"architecture": GPU_ARCHITECTURES[model]}

    if model in CPU_RANGES and gpus == 0:
        cpu = _field(item, "cpu")
        cpu_model = cpu.get("model") if isinstance(cpu, dict) else None
        if not isinstance(cpu_model, str) or cpu_model not in CPU_MODELS:
            return None
        cpu_type, architecture = CPU_MODELS[cpu_model]
        return {"architecture": architecture, "range": CPU_RANGES[model], "cpu_type": cpu_type}

    return None


def parse_instance_types(
    eur: dict[str, dict], usd: dict[str, dict]
) -> tuple[list[dict], list[dict], list[str]]:
    """Return (CPU instances, GPU instances, instance types left out for review)."""
    instances: list[dict] = []
    gpu_instances: list[dict] = []
    unknown: list[str] = []
    seen_ids: set[str] = set()

    for name, item in eur.items():
        best_for = _field(item, "best_for")
        if not isinstance(best_for, list):
            raise common.FetchError(f"verda: {name} best_for is not a list")
        confidential = CONFIDENTIAL_TAG in best_for
        model = _text(item, "model")

        if confidential and model not in GPU_ARCHITECTURES and model not in CPU_RANGES:
            continue

        # A confidential type inside a tracked family would be a new kind of
        # listing; it is reported rather than priced as the standard type.
        hand_kept = None if confidential else _hand_kept(item)
        if hand_kept is None:
            unknown.append(name)
            continue

        if name not in usd:
            raise common.FetchError(f"verda: {name} is missing from the usd response")

        hourly, spot = _location_prices(item)
        usd_hourly, _ = _location_prices(usd[name])

        instance_id = name.lower().replace(".", "-")
        if instance_id in seen_ids:
            raise common.FetchError(f"verda: two instance types map to the id {instance_id!r}")
        seen_ids.add(instance_id)

        specs = {
            "id": instance_id,
            "name": name,
            "vcpu": _positive(item, "cpu", "number_of_cores"),
            "ram_gb": _positive(item, "memory", "size_in_gigabytes", integer=False),
            "disk_gb": 0,
        }
        prices = {
            "price_hourly": hourly,
            "price_monthly": round(hourly * HOURS_PER_MONTH, 2),
            "price_spot_hourly": spot,
            "price_usd_hourly": usd_hourly,
            "currency": "EUR",
            "architecture": hand_kept["architecture"],
            "location": LOCATION,
        }

        if "range" in hand_kept:
            instances.append({
                **specs,
                "disk_type": "block-storage-required",
                **prices,
                "category": "dedicated",
                "range": hand_kept["range"],
                "cpu_type": hand_kept["cpu_type"],
            })
        else:
            gpu_instances.append({
                **specs,
                "gpu": f"{_text(item, 'manufacturer')} {_text(item, 'name')}",
                "gpu_count": _positive(item, "gpu", "number_of_gpus"),
                **prices,
                "category": "gpu",
            })

    return instances, gpu_instances, sorted(unknown)


def fetch(ctx: common.Context) -> dict[str, Any]:
    eur = _index(ctx.http_get_json(EUR_URL), "eur")
    usd = _index(ctx.http_get_json(USD_URL), "usd")

    instances, gpu_instances, unknown = parse_instance_types(eur, usd)

    if len(instances) < MIN_INSTANCES:
        raise common.FetchError(
            f"verda: only {len(instances)} CPU instance types parsed (expected >= {MIN_INSTANCES}); "
            "API structure changed?"
        )
    if len(gpu_instances) < MIN_GPU_INSTANCES:
        raise common.FetchError(
            f"verda: only {len(gpu_instances)} GPU instance types parsed (expected >= {MIN_GPU_INSTANCES}); "
            "API structure changed?"
        )

    return {
        "provider": "verda",
        "fetched_at": common.now_iso(),
        "source": "Verda public API, /v1/instance-types (EUR list prices, FIN-01)",
        "source_url": EUR_URL,
        "manual": False,
        "instances": instances,
        "gpu_instances": gpu_instances,
        # Always set, even when empty: the merge onto the existing file is
        # shallow and would otherwise never clear a stale list.
        "unknown_plan_codes": unknown,
    }
