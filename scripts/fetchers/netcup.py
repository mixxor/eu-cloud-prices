"""netcup — product data embedded in the public server pages (no authentication).

netcup has no price API. Every overview page under /en/server/ ships its data
as a Nuxt payload (``<script id="__NUXT_DATA__">``): one card per plan with the
spec lines the customer sees, and one product per contract term and location
with its net monthly price. Specs are read from those spec lines, never from
the plan name.

The price recorded is what netcup's own cards advertise: the plan with IPv4 +
IPv6 connectivity. Where a product does not include an IPv4 address
(``includedIpv4: 0``), the net price of that networking option is added. The
overview payload does not carry it, so it is read from the product page of the
first plan of each line (``networkingConfiguration``, option ``ipv4_ipv6``).
That page also states ``netPrice``, which is checked against the overview
price so a switch to gross prices cannot go unnoticed.

``includedIpv4: null`` states nothing. The vGPU plans went from 1 to null in
Dec 2026 while the vGPU page still says "This tariff includes a static IP
address". Such a plan's own product page decides: if it sells networking
options, the IPv4 one is added; if it sells none, there is nothing to add.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Any

from . import common
from .common import HOURS_PER_MONTH

BASE_URL = "https://www.netcup.com"
#: robots.txt disallows /api/ and /en/product/; everything read here, the
#: product pages included, lives under /en/server/.
SERVER_PATH = "/en/server/"
SOURCE_URL = f"{BASE_URL}{SERVER_PATH}vps"
SOURCE = (
    "netcup.com/en/server/vps, /vps-lite, /arm-server, /root-server, /vgpu "
    "(embedded page data: net prices, 1-month term or the plan's only term, "
    "automatic EU location, incl. the IPv4 + IPv6 networking option)"
)

#: Plans sold with several terms and locations are tracked at the 1-month term
#: with automatic location selection ("EU"). The named locations (NUE, VIE,
#: MNZ, AMS, SIN) cost more; 12/24-month terms are commitment discounts.
TRACKED_TERM_MONTHS = 1
TRACKED_LOCATION = "EU"
LOCATION = "eu"

#: Key of the default "IPv4 + IPv6 Connectivity" entry in a product page's
#: ``networkingConfiguration``. Its ``price`` is net, like ``netPrice``: the
#: page renders 0.5 as "€0.60 (incl. 19% VAT)".
IPV4_OPTION = "ipv4_ipv6"

#: 25 plans across the five pages in Dec 2026.
MIN_INSTANCES = 20

#: netcup rounds disk sizes on the cards to binary terabytes: the cards say
#: "1 TB" / "1,5 TB" / "2 TB" where the product pages say 1024 / 1536 / 2048 GB.
GB_PER_TB = 1024

DISK_TYPES = {"SSD": "ssd", "NVMe": "nvme", "NVMe SSD": "nvme"}


@dataclass(frozen=True)
class ProductLine:
    """One overview page, plus the fields its cards do not state.

    ``cpu_label`` is the qualifier the cards of that page put on the CPU line
    ("x86", "ARM64" or "dedicated"). It is checked on every card, so
    ``architecture`` and ``dedicated`` below are only ever applied to cards
    that say what the table assumes.
    """

    page: str
    category: str
    architecture: str
    cpu_label: str
    dedicated: bool = False
    tier: str | None = None
    gpu: bool = False
    #: prices/netcup.json carries a redundant ``arch`` key on the ARM plans.
    arch_key: bool = False


#: In the order of prices/netcup.json. The root-server and vGPU cards name the
#: CPU model (AMD EPYC) rather than the architecture, hence x86 from here.
LINES = (
    ProductLine("vps-lite", "vps", "x86", "x86", tier="lite"),
    ProductLine("vps", "vps", "x86", "x86"),
    ProductLine("arm-server", "vps", "arm64", "ARM64", arch_key=True),
    ProductLine("root-server", "dedicated", "x86", "dedicated", dedicated=True),
    ProductLine("vgpu", "gpu", "x86", "dedicated", dedicated=True, gpu=True),
)

_PAYLOAD_RE = re.compile(r'<script\b[^>]*\bid="__NUXT_DATA__"[^>]*>(.*?)</script>', re.S)

#: Nuxt marks reactive values as ["Reactive", <index>]; the value is the target.
_WRAPPERS = frozenset({"Reactive", "ShallowReactive", "Ref", "ShallowRef"})

# Spec lines as rendered on the cards, e.g. "2 vCore (x86)", "4 dedicated
# cores", "16 GB DDR5 RAM (ECC)", "1,5 TB NVMe". Matched in full.
_CPU_RE = re.compile(r"(\d+) (?:vCore \((x86|ARM64|dedicated)\)|(dedicated) cores)")
_RAM_RE = re.compile(r"(\d+) GB (?:DDR5 )?RAM(?: \(ECC\))?")
_DISK_RE = re.compile(r"(\d+)(?:[.,](\d))? (GB|TB) (NVMe SSD|NVMe|SSD)")
_VRAM_RE = re.compile(r"(\d+) GB VRAM \(dedicated\)")
_GPU_RE = re.compile(r"(NVIDIA)™ (\S+)")

_PRODUCT_NAME_RE = re.compile(r"(?P<title>.+) iv (?P<term>\d+)M (?P<location>[A-Z]+)")
_PRODUCT_PATH_RE = re.compile(re.escape(SERVER_PATH) + r"[A-Za-z0-9._-]+(?:/[A-Za-z0-9._-]+)*")


def decode_nuxt_payload(html: str, url: str) -> Any:
    """Return the page's Nuxt payload as plain nested dicts and lists.

    The payload is devalue-encoded: one flat JSON array in which objects and
    arrays hold indexes into that same array instead of values, and entry 0 is
    the root.
    """
    scripts = _PAYLOAD_RE.findall(html)
    if len(scripts) != 1:
        raise common.FetchError(f"netcup: expected one __NUXT_DATA__ script in {url}, found {len(scripts)}")
    try:
        table = json.loads(scripts[0])
    except ValueError as exc:
        raise common.FetchError(f"netcup: __NUXT_DATA__ in {url} is not valid JSON: {exc}") from exc
    if not isinstance(table, list) or not table:
        raise common.FetchError(f"netcup: __NUXT_DATA__ in {url} is not a non-empty array")

    memo: dict[int, Any] = {}

    def resolve(ref: Any) -> Any:
        if isinstance(ref, bool) or not isinstance(ref, int):
            raise common.FetchError(f"netcup: malformed reference {ref!r} in the payload of {url}")
        # Negative references are devalue's constants for undefined, array
        # holes, NaN and the infinities - "no value" for everything read here.
        if ref < 0:
            return None
        if ref >= len(table):
            raise common.FetchError(f"netcup: reference {ref} points outside the payload of {url}")
        if ref in memo:
            return memo[ref]

        raw = table[ref]
        if isinstance(raw, dict):
            # Registered before descending: the payload may be cyclic.
            out: dict[str, Any] = {}
            memo[ref] = out
            for key, child in raw.items():
                out[key] = resolve(child)
            return out
        if isinstance(raw, list):
            if raw and isinstance(raw[0], str):
                # A tagged value. Only the reactivity wrappers sit on the way
                # to the product data; Set, Map, Date, NuxtError etc. do not.
                value = resolve(raw[1]) if raw[0] in _WRAPPERS and len(raw) == 2 else None
                memo[ref] = value
                return value
            items: list[Any] = []
            memo[ref] = items
            for child in raw:
                items.append(resolve(child))
            return items
        memo[ref] = raw
        return raw

    try:
        return resolve(0)
    except RecursionError as exc:
        raise common.FetchError(f"netcup: payload of {url} is nested too deeply to decode") from exc


def find_product_cards(payload: Any, url: str) -> list[dict]:
    """All plan cards of a page, in page order: the entries of a ``cards`` list that sell a product."""
    cards: list[dict] = []
    seen: set[int] = set()
    stack = [payload]
    while stack:
        node = stack.pop()
        if not isinstance(node, (dict, list)) or id(node) in seen:
            continue
        seen.add(id(node))
        if isinstance(node, dict):
            block = node.get("cards")
            if isinstance(block, list):
                cards.extend(
                    card for card in block
                    if isinstance(card, dict) and ("productGroup" in card or "product" in card)
                )
            children = list(node.values())
        else:
            children = node
        # Reversed, so the stack pops them in document order.
        stack.extend(reversed(children))

    if not cards:
        raise common.FetchError(f"netcup: no product cards found in {url}")
    return cards


def _require_int(value: Any, what: str, where: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise common.FetchError(f"netcup: {what} of {where} is {value!r}, expected an integer")
    return value


def _require_price(value: Any, what: str, where: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or value < 0:
        raise common.FetchError(f"netcup: {what} of {where} is {value!r}, expected a non-negative number")
    return float(value)


def _spec_lines(card: dict, title: str) -> list[str]:
    features = card.get("features")
    if not isinstance(features, list) or not features:
        raise common.FetchError(f"netcup: card {title!r} has no feature list")
    lines = []
    for feature in features:
        if not isinstance(feature, dict):
            raise common.FetchError(f"netcup: card {title!r} has a malformed feature entry")
        parts = [feature.get("highlightedText"), feature.get("description")]
        if not all(part is None or isinstance(part, str) for part in parts):
            raise common.FetchError(f"netcup: card {title!r} has a non-text feature entry")
        # The two halves are rendered side by side; the CMS text carries stray
        # line breaks and padding.
        lines.append(" ".join(" ".join(part for part in parts if part).split()))
    return lines


def _single_match(pattern: re.Pattern, lines: list[str], what: str, title: str) -> re.Match:
    matches = [m for m in (pattern.fullmatch(line) for line in lines) if m]
    if len(matches) != 1:
        raise common.FetchError(
            f"netcup: card {title!r} has {len(matches)} {what} lines, expected exactly one (lines: {lines})"
        )
    return matches[0]


def parse_specs(card: dict, title: str, line: ProductLine) -> dict[str, Any]:
    """vCPU, RAM, disk (and GPU) from the card's own spec lines."""
    lines = _spec_lines(card, title)

    cpu = _single_match(_CPU_RE, lines, "CPU", title)
    cpu_label = cpu.group(2) or cpu.group(3)
    if cpu_label != line.cpu_label:
        raise common.FetchError(
            f"netcup: card {title!r} on /{line.page} says {cpu_label!r} cores, expected {line.cpu_label!r}"
        )

    ram = _single_match(_RAM_RE, lines, "RAM", title)

    disk = _single_match(_DISK_RE, lines, "disk", title)
    tenths = int(disk.group(1)) * 10 + int(disk.group(2) or 0)
    disk_gb, remainder = divmod(tenths * (GB_PER_TB if disk.group(3) == "TB" else 1), 10)
    if remainder:
        raise common.FetchError(f"netcup: card {title!r} has a fractional disk size {disk.group(0)!r}")

    specs: dict[str, Any] = {
        "vcpu": int(cpu.group(1)),
        "ram_gb": int(ram.group(1)),
        "disk_gb": disk_gb,
        "disk_type": DISK_TYPES[disk.group(4)],
    }
    if min(specs["vcpu"], specs["ram_gb"], specs["disk_gb"]) < 1:
        raise common.FetchError(f"netcup: card {title!r} has a zero spec (lines: {lines})")

    if line.gpu:
        gpu = _single_match(_GPU_RE, lines, "GPU", title)
        specs["gpu"] = f"{gpu.group(1)} {gpu.group(2)}"
        specs["vram_gb"] = int(_single_match(_VRAM_RE, lines, "VRAM", title).group(1))
    return specs


def select_product(card: dict, title: str) -> dict:
    """The product whose price is tracked: 1-month term, automatic EU location.

    A card with a single product (the Lite plans with their fixed minimum
    term, the vGPU plans) has nothing to choose from; that product is it.
    """
    group, single = card.get("productGroup"), card.get("product")
    if isinstance(group, dict) and single is None:
        products = group.get("products")
    elif isinstance(single, dict) and group is None:
        products = [single]
    else:
        raise common.FetchError(f"netcup: card {title!r} has neither a product nor a product group")
    if not isinstance(products, list) or not products:
        raise common.FetchError(f"netcup: card {title!r} lists no products")

    for product in products:
        name = product.get("name") if isinstance(product, dict) else None
        if not isinstance(name, str) or not name.startswith(f"{title} iv"):
            raise common.FetchError(f"netcup: card {title!r} lists a product named {name!r}")
        _require_int(product.get("minimumContractPeriod"), "minimumContractPeriod", repr(name))

    if len(products) == 1:
        chosen = products[0]
    else:
        tracked = []
        for product in products:
            name = product["name"]
            match = _PRODUCT_NAME_RE.fullmatch(name)
            if not match or match["title"] != title:
                raise common.FetchError(f"netcup: cannot read term and location from product name {name!r}")
            if int(match["term"]) != product["minimumContractPeriod"]:
                raise common.FetchError(
                    f"netcup: product {name!r} has minimumContractPeriod {product['minimumContractPeriod']}"
                )
            if match["location"] == TRACKED_LOCATION and product["minimumContractPeriod"] == TRACKED_TERM_MONTHS:
                tracked.append(product)
        if len(tracked) != 1:
            raise common.FetchError(
                f"netcup: card {title!r} has {len(tracked)} products for the "
                f"{TRACKED_TERM_MONTHS}-month {TRACKED_LOCATION} variant, expected exactly one"
            )
        chosen = tracked[0]

    name = chosen["name"]
    _require_int(chosen.get("id"), "id", repr(name))
    if chosen["minimumContractPeriod"] < 1:
        raise common.FetchError(f"netcup: product {name!r} has minimumContractPeriod {chosen['minimumContractPeriod']}")
    if _require_price(chosen.get("price"), "price", repr(name)) <= 0:
        raise common.FetchError(f"netcup: product {name!r} has no price")
    if "includedIpv4" not in chosen:
        raise common.FetchError(f"netcup: product {name!r} has no includedIpv4 field")
    # null is settled by the product page, see fetch_line().
    if chosen["includedIpv4"] is not None:
        if _require_int(chosen["includedIpv4"], "includedIpv4", repr(name)) not in (0, 1):
            raise common.FetchError(f"netcup: product {name!r} has includedIpv4 {chosen['includedIpv4']}")
    return chosen


def product_page_url(product: dict) -> str:
    full_url = product.get("fullUrl")
    # The fragment only preselects a variant in the browser.
    path = full_url.split("#", 1)[0] if isinstance(full_url, str) else ""
    if not _PRODUCT_PATH_RE.fullmatch(path) or ".." in path:
        raise common.FetchError(
            f"netcup: product {product['name']!r} links to {full_url!r}, expected a page under {SERVER_PATH}"
        )
    return BASE_URL + path


def parse_ipv4_surcharge(payload: Any, product: dict, url: str) -> float:
    """Net monthly price of the IPv4 + IPv6 option for ``product``, from its product page.

    0 if the overview does not state whether IPv4 is included and the product
    page sells no networking options.
    """
    name = product["name"]
    data = payload.get("data") if isinstance(payload, dict) else None
    blocks = [
        block["data"] for block in (data.values() if isinstance(data, dict) else [])
        if isinstance(block, dict) and block.get("type") == "product" and isinstance(block.get("data"), dict)
    ]
    if len(blocks) != 1:
        raise common.FetchError(f"netcup: expected one product block in {url}, found {len(blocks)}")

    # The page describes the plan's primary variant and repeats every variant
    # (term x location) under "variants"; the overview's product id is the
    # variant's additionalConfiguration.id.
    variants = blocks[0].get("variants")
    candidates = [blocks[0]] + (variants if isinstance(variants, list) else [])
    surcharges = set()
    for variant in candidates:
        config = variant.get("additionalConfiguration") if isinstance(variant, dict) else None
        if not isinstance(config, dict) or config.get("id") != product["id"]:
            continue

        net = _require_price(variant.get("netPrice"), "netPrice", f"{name!r} in {url}")
        if abs(net - product["price"]) > 0.005:
            raise common.FetchError(
                f"netcup: overview price {product['price']} of {name!r} is not the net price {net} stated in {url}"
            )

        options = variant.get("networkingConfiguration")
        if options is None and product["includedIpv4"] is None:
            surcharges.add(0.0)
            continue
        prices = [
            option.get("price") for option in (options if isinstance(options, list) else [])
            if isinstance(option, dict) and option.get("option") == IPV4_OPTION
        ]
        if len(prices) != 1:
            raise common.FetchError(
                f"netcup: {name!r} in {url} has {len(prices)} {IPV4_OPTION!r} networking options, expected one"
            )
        surcharges.add(_require_price(prices[0], f"{IPV4_OPTION} price", f"{name!r} in {url}"))

    if len(surcharges) != 1:
        raise common.FetchError(
            f"netcup: {url} gives {len(surcharges)} IPv4 prices for {name!r} (id {product['id']}), expected one"
        )
    return surcharges.pop()


def plan_id(title: str) -> str:
    """The id prices/netcup.json uses for a plan: "VPS 500 ARM G12.5" -> "vps-500-arm-g12-5"."""
    return re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-")


def build_instance(title: str, line: ProductLine, specs: dict, product: dict, surcharge: float) -> dict:
    monthly = round(product["price"] + surcharge, 2)
    term = product["minimumContractPeriod"]

    # Key order follows prices/netcup.json so a refresh diffs as price changes only.
    instance: dict[str, Any] = {
        "id": plan_id(title),
        "name": title,
        "vcpu": specs["vcpu"],
        "ram_gb": specs["ram_gb"],
        "disk_gb": specs["disk_gb"],
        "price_monthly": monthly,
        "category": line.category,
    }
    if line.arch_key:
        instance["arch"] = line.architecture
    if line.dedicated:
        instance["dedicated"] = True
    if line.gpu:
        instance["gpu"] = specs["gpu"]
        instance["vram_gb"] = specs["vram_gb"]
    instance.update({
        "disk_type": specs["disk_type"],
        "price_hourly": round(monthly / HOURS_PER_MONTH, 4),
        "currency": "EUR",
        "architecture": line.architecture,
        "location": LOCATION,
    })
    if line.tier:
        instance["tier"] = line.tier
    if term != TRACKED_TERM_MONTHS:
        instance["notes"] = f"Only offered with a {term}-month minimum contract term."
    return instance


def fetch_line(ctx: common.Context, line: ProductLine) -> list[dict]:
    url = f"{BASE_URL}{SERVER_PATH}{line.page}"
    cards = find_product_cards(decode_nuxt_payload(ctx.http_get_text(url), url), url)

    instances = []
    ipv4_surcharge: float | None = None
    for card in cards:
        title = card.get("title")
        if not isinstance(title, str) or not title.strip():
            raise common.FetchError(f"netcup: a card in {url} has no title")
        title = title.strip()

        specs = parse_specs(card, title, line)
        product = select_product(card, title)

        surcharge = 0.0
        if product["includedIpv4"] is None:
            page_url = product_page_url(product)
            page = decode_nuxt_payload(ctx.http_get_text(page_url), page_url)
            surcharge = parse_ipv4_surcharge(page, product, page_url)
        elif product["includedIpv4"] == 0:
            # One product page per line, not per plan: the option is priced
            # identically on every plan (checked on the first and last plan of
            # each line in Dec 2026), and 23 extra requests a run buy nothing.
            if ipv4_surcharge is None:
                page_url = product_page_url(product)
                page = decode_nuxt_payload(ctx.http_get_text(page_url), page_url)
                ipv4_surcharge = parse_ipv4_surcharge(page, product, page_url)
            surcharge = ipv4_surcharge

        instances.append(build_instance(title, line, specs, product, surcharge))
    return instances


def fetch(ctx: common.Context) -> dict:
    instances: list[dict] = []
    for line in LINES:
        instances.extend(fetch_line(ctx, line))

    ids = [instance["id"] for instance in instances]
    duplicates = sorted({i for i in ids if ids.count(i) > 1})
    if duplicates:
        raise common.FetchError(f"netcup: plans listed more than once: {duplicates}")
    if len(instances) < MIN_INSTANCES:
        raise common.FetchError(
            f"netcup: only {len(instances)} plans found, expected at least {MIN_INSTANCES}; page layout changed?"
        )

    return {
        "provider": "netcup",
        "fetched_at": common.now_iso(),
        "source": SOURCE,
        "source_url": SOURCE_URL,
        "manual": False,
        "instances": instances,
    }
