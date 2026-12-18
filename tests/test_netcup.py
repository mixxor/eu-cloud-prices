"""netcup fetcher: reads the Nuxt payload embedded in the /en/server/ pages.

The fixtures are the pages recorded on 2026-12-02 with the markup removed and
the payload trimmed (each file says how in its leading comment). No network:
fetch() runs against a fake ctx that serves them by URL.
"""
import copy
import json
from pathlib import Path

import jsonschema
import pytest

from scripts.fetchers import common, netcup

ROOT = Path(__file__).parent.parent
FIXTURES = Path(__file__).parent / "fixtures"
SCHEMA = json.loads((ROOT / "prices" / "schema.json").read_text())

BASE = "https://www.netcup.com/en/server/"
VPS, LITE, ARM, ROOT_SERVER, VGPU = (BASE + p for p in ("vps", "vps-lite", "arm-server", "root-server", "vgpu"))
VPS_PRODUCT = BASE + "vps/vps-500-g12.5-iv-24m-eu"
LITE_PRODUCT = BASE + "vps/vps-pico-g11.5s-iv-12m-nue"
ARM_PRODUCT = BASE + "arm-server/vps-500-arm-g12.5-iv-24m-eu"
ROOT_PRODUCT = BASE + "root-server/rs-500-g12.5-iv-24m-eu"
VGPU_7_PRODUCT = BASE + "gpu/rs-2000-vgpu-7-iv"
VGPU_14_PRODUCT = BASE + "gpu/rs-4000-vgpu-14-iv"

#: id -> (vcpu, ram_gb, disk_gb, disk_type, net price on the card, IPv4 option, price_monthly)
EXPECTED = {
    "vps-pico-g11-5s": (1, 1, 30, "ssd", 1.35, 0.5, 1.85),
    "vps-nano-g11-5s": (2, 2, 60, "ssd", 2.6, 0.5, 3.1),
    "vps-lite-1-g12-5s": (2, 4, 80, "ssd", 4.42, 0.5, 4.92),
    "vps-lite-2-g12-5s": (4, 8, 160, "ssd", 7.48, 0.5, 7.98),
    "vps-lite-3-g12-5s": (8, 16, 320, "ssd", 13.5, 0.5, 14.0),
    "vps-lite-4-g12-5s": (16, 32, 640, "ssd", 25.43, 0.5, 25.93),
    "vps-500-g12-5": (2, 4, 64, "ssd", 7.48, 0.5, 7.98),
    "vps-1000-g12-5": (4, 8, 128, "ssd", 13.51, 0.5, 14.01),
    "vps-2000-g12-5": (8, 16, 256, "ssd", 25.51, 0.5, 26.01),
    "vps-4000-g12-5": (12, 32, 512, "ssd", 43.33, 0.5, 43.83),
    "vps-8000-g12-5": (16, 64, 1024, "ssd", 64.34, 0.5, 64.84),
    "vps-500-arm-g12-5": (2, 4, 64, "nvme", 7.48, 0.5, 7.98),
    "vps-1000-arm-g12-5": (4, 8, 128, "nvme", 13.51, 0.5, 14.01),
    "vps-2000-arm-g12-5": (8, 16, 256, "nvme", 25.51, 0.5, 26.01),
    "vps-4000-arm-g12-5": (12, 32, 512, "nvme", 43.34, 0.5, 43.84),
    "vps-8000-arm-g12-5": (16, 64, 1024, "nvme", 64.34, 0.5, 64.84),
    "rs-500-g12-5": (2, 4, 64, "nvme", 11.99, 0.5, 12.49),
    "rs-1000-g12-5": (4, 8, 128, "nvme", 20.5, 0.5, 21.0),
    "rs-2000-g12-5": (8, 16, 256, "nvme", 38.83, 0.5, 39.33),
    "rs-4000-g12-5": (12, 32, 512, "nvme", 74.7, 0.5, 75.2),
    "rs-8000-g12-5": (16, 64, 1024, "nvme", 142.93, 0.5, 143.43),
    "rs-12000-g12-5": (20, 96, 1536, "nvme", 209.1, 0.5, 209.6),
    "rs-16000-g12-5": (24, 128, 2048, "nvme", 279.23, 0.5, 279.73),
    "rs-2000-vgpu-7": (8, 16, 512, "nvme", 102.33, 0.0, 102.33),
    "rs-4000-vgpu-14": (12, 32, 1024, "nvme", 195.32, 0.0, 195.32),
}


def fixture_path(url: str) -> Path:
    rel = url.removeprefix(BASE)
    if "/" in rel:
        return FIXTURES / f"netcup_product_{rel.rsplit('/', 1)[1]}.html"
    return FIXTURES / f"netcup_{rel}.html"


def encode(value) -> list:
    """Flatten a decoded payload back into devalue's index table (shared objects stay shared)."""
    table: list = []
    memo: dict[int, int] = {}

    def put(node) -> int:
        if isinstance(node, (dict, list)) and id(node) in memo:
            return memo[id(node)]
        index = len(table)
        table.append(None)
        if isinstance(node, dict):
            memo[id(node)] = index
            table[index] = {key: put(child) for key, child in node.items()}
        elif isinstance(node, list):
            memo[id(node)] = index
            table[index] = [put(child) for child in node]
        else:
            table[index] = node
        return index

    put(value)
    return table


def page(payload) -> str:
    body = json.dumps(encode(payload)).replace("<", "\\u003C")
    return f'<html><body><script type="application/json" id="__NUXT_DATA__">{body}</script></body></html>'


def decoded(url: str):
    return netcup.decode_nuxt_payload(fixture_path(url).read_text(encoding="utf-8"), url)


def cards_of(payload) -> list[dict]:
    return netcup.find_product_cards(payload, "test")


def card(payload, title: str) -> dict:
    return next(c for c in cards_of(payload) if c["title"] == title)


def products_of(payload, title: str) -> list[dict]:
    return card(payload, title)["productGroup"]["products"]


def product(payload, title: str, name: str) -> dict:
    return next(p for p in products_of(payload, title) if p["name"] == name)


def set_feature(payload, title: str, index: int, highlighted, description) -> None:
    feature = card(payload, title)["features"][index]
    feature["highlightedText"], feature["description"] = highlighted, description


def variant(payload, product_id: int) -> dict:
    [block] = [b["data"] for b in payload["data"].values() if isinstance(b, dict) and b.get("type") == "product"]
    return next(v for v in block["variants"] if v["additionalConfiguration"]["id"] == product_id)


class Site:
    """Fake upstream: serves the fixtures, or a rewritten page for the URLs in ``pages``."""

    def __init__(self, pages: dict[str, str] | None = None):
        self.pages = pages or {}
        self.calls: list[str] = []

    def get_text(self, url, headers=None):
        self.calls.append(url)
        if url in self.pages:
            return self.pages[url]
        path = fixture_path(url)
        if not path.exists():
            raise common.FetchError(f"GET {url} failed: HTTP Error 404: Not Found")
        return path.read_text(encoding="utf-8")

    def fetch(self) -> dict:
        return netcup.fetch(common.Context(prices_dir=ROOT / "prices", http_get_text=self.get_text))


def fetch_with(url: str, mutate) -> tuple[dict, Site]:
    """fetch() with the page at ``url`` replaced by its fixture after ``mutate(payload)``."""
    payload = decoded(url)
    mutate(payload)
    site = Site({url: page(payload)})
    return site.fetch(), site


def fails_with(url: str, mutate, match: str) -> Site:
    payload = decoded(url)
    mutate(payload)
    site = Site({url: page(payload)})
    with pytest.raises(common.FetchError, match=match):
        site.fetch()
    return site


@pytest.fixture(scope="module")
def result() -> tuple[dict, Site]:
    site = Site()
    return site.fetch(), site


@pytest.fixture(scope="module")
def by_id(result) -> dict[str, dict]:
    return {inst["id"]: inst for inst in result[0]["instances"]}


# --- happy path -------------------------------------------------------------


def test_every_plan_of_the_five_pages_with_exact_specs_and_prices(result, by_id):
    payload, _ = result
    # lite, vps, arm, root, vgpu - the order of prices/netcup.json
    assert [inst["id"] for inst in payload["instances"]] == list(EXPECTED)
    for plan_id, (vcpu, ram_gb, disk_gb, disk_type, _net, _ipv4, monthly) in EXPECTED.items():
        inst = by_id[plan_id]
        assert (inst["vcpu"], inst["ram_gb"], inst["disk_gb"], inst["disk_type"]) == (vcpu, ram_gb, disk_gb, disk_type)
        assert inst["price_monthly"] == monthly, plan_id
        assert inst["currency"] == "EUR" and inst["location"] == "eu"


def test_price_is_the_net_card_price_plus_the_net_ipv4_option(by_id):
    for plan_id, (*_specs, net, ipv4, monthly) in EXPECTED.items():
        assert by_id[plan_id]["price_monthly"] == round(net + ipv4, 2) == monthly
    # vGPU products include an IPv4 address (includedIpv4: 1): nothing is added
    assert by_id["rs-2000-vgpu-7"]["price_monthly"] == 102.33


def test_instances_carry_the_fields_and_key_order_of_the_price_file(by_id):
    assert by_id["vps-pico-g11-5s"] == {
        "id": "vps-pico-g11-5s", "name": "VPS pico G11.5s", "vcpu": 1, "ram_gb": 1, "disk_gb": 30,
        "price_monthly": 1.85, "category": "vps", "disk_type": "ssd", "price_hourly": 0.0025,
        "currency": "EUR", "architecture": "x86", "location": "eu", "tier": "lite",
        "notes": "Only offered with a 12-month minimum contract term.",
    }
    assert by_id["vps-1000-g12-5"] == {
        "id": "vps-1000-g12-5", "name": "VPS 1000 G12.5", "vcpu": 4, "ram_gb": 8, "disk_gb": 128,
        "price_monthly": 14.01, "category": "vps", "disk_type": "ssd", "price_hourly": 0.0192,
        "currency": "EUR", "architecture": "x86", "location": "eu",
    }
    assert by_id["vps-8000-arm-g12-5"] == {
        "id": "vps-8000-arm-g12-5", "name": "VPS 8000 ARM G12.5", "vcpu": 16, "ram_gb": 64, "disk_gb": 1024,
        "price_monthly": 64.84, "category": "vps", "arch": "arm64", "disk_type": "nvme",
        "price_hourly": 0.0888, "currency": "EUR", "architecture": "arm64", "location": "eu",
    }
    assert by_id["rs-12000-g12-5"] == {
        "id": "rs-12000-g12-5", "name": "RS 12000 G12.5", "vcpu": 20, "ram_gb": 96, "disk_gb": 1536,
        "price_monthly": 209.6, "category": "dedicated", "dedicated": True, "disk_type": "nvme",
        "price_hourly": 0.2871, "currency": "EUR", "architecture": "x86", "location": "eu",
    }
    assert by_id["rs-4000-vgpu-14"] == {
        "id": "rs-4000-vgpu-14", "name": "RS 4000 vGPU 14", "vcpu": 12, "ram_gb": 32, "disk_gb": 1024,
        "price_monthly": 195.32, "category": "gpu", "dedicated": True, "gpu": "NVIDIA H200", "vram_gb": 14,
        "disk_type": "nvme", "price_hourly": 0.2676, "currency": "EUR", "architecture": "x86", "location": "eu",
    }
    # dict equality ignores order; the file's key order is part of the contract
    assert list(by_id["rs-4000-vgpu-14"]) == [
        "id", "name", "vcpu", "ram_gb", "disk_gb", "price_monthly", "category", "dedicated", "gpu", "vram_gb",
        "disk_type", "price_hourly", "currency", "architecture", "location",
    ]
    assert list(by_id["vps-pico-g11-5s"])[-2:] == ["tier", "notes"]


def test_fixed_term_plans_say_so_and_one_month_plans_do_not(by_id):
    notes = {plan_id: inst.get("notes") for plan_id, inst in by_id.items() if "notes" in inst}
    assert notes == {
        "vps-pico-g11-5s": "Only offered with a 12-month minimum contract term.",
        "vps-nano-g11-5s": "Only offered with a 6-month minimum contract term.",
        "vps-lite-1-g12-5s": "Only offered with a 6-month minimum contract term.",
        "vps-lite-2-g12-5s": "Only offered with a 3-month minimum contract term.",
        "vps-lite-3-g12-5s": "Only offered with a 2-month minimum contract term.",
    }
    assert by_id["vps-lite-4-g12-5s"]["tier"] == "lite"
    assert {plan_id for plan_id, inst in by_id.items() if inst.get("tier")} == {
        plan_id for plan_id in by_id if plan_id.startswith(("vps-pico", "vps-nano", "vps-lite"))
    }


def test_payload_validates_against_schema(result):
    payload, _ = result
    jsonschema.validate(payload, SCHEMA, format_checker=jsonschema.FormatChecker())
    for inst in payload["instances"]:
        jsonschema.validate(inst, {**SCHEMA["$defs"]["instance"], "$defs": SCHEMA["$defs"]})


def test_payload_has_only_fetcher_owned_keys(result):
    payload, _ = result
    assert set(payload) == {"provider", "fetched_at", "source", "source_url", "manual", "instances"}
    assert set(payload) <= common.FETCHER_OWNED_KEYS
    for hand_kept in ("load_balancer", "block_storage", "egress", "object_storage",
                      "control_plane_cost", "notes", "vat_included", "gpu_instances"):
        assert hand_kept not in payload
    assert payload["provider"] == "netcup"
    assert payload["manual"] is False
    assert payload["source_url"] == VPS


def test_a_month_is_730_hours(by_id):
    assert common.HOURS_PER_MONTH == 730
    for inst in by_id.values():
        assert inst["price_hourly"] == round(inst["price_monthly"] / 730, 4)
    assert by_id["rs-16000-g12-5"]["price_hourly"] == 0.3832


def test_nine_requests_all_under_en_server(result):
    _, site = result
    # one overview page per line, plus one product page for each line that
    # sells without an IPv4 address; vGPU needs none
    assert site.calls == [
        LITE, LITE_PRODUCT, VPS, VPS_PRODUCT, ARM, ARM_PRODUCT, ROOT_SERVER, ROOT_PRODUCT, VGPU,
    ]
    assert all(url.startswith("https://www.netcup.com/en/server/") and "#" not in url for url in site.calls)


# --- skip rules -------------------------------------------------------------


def test_only_the_one_month_eu_product_of_a_card_is_priced():
    payload = decoded(VPS)
    rows = {p["name"]: p["price"] for p in products_of(payload, "VPS 500 G12.5")}
    # the fixture carries the cheaper commitment terms and the dearer fixed locations
    assert rows["VPS 500 G12.5 iv 24M EU"] == 5.4
    assert rows["VPS 500 G12.5 iv 12M EU"] == 6.44
    assert rows["VPS 500 G12.5 iv 1M NUE"] == 8.68
    assert rows["VPS 500 G12.5 iv 1M SIN"] == 16.2
    assert len(rows) == 18

    chosen = netcup.select_product(card(payload, "VPS 500 G12.5"), "VPS 500 G12.5")
    assert (chosen["name"], chosen["price"], chosen["id"]) == ("VPS 500 G12.5 iv 1M EU", 7.48, 8144)


def test_changing_skipped_rows_does_not_move_the_price(by_id):
    def cheapen(payload):
        for row in products_of(payload, "VPS 500 G12.5"):
            if row["name"] != "VPS 500 G12.5 iv 1M EU":
                row["price"] = 0.01

    payload, _ = fetch_with(VPS, cheapen)
    assert {i["id"]: i for i in payload["instances"]}["vps-500-g12-5"] == by_id["vps-500-g12-5"]


def test_sold_out_plans_are_still_listed(by_id):
    payload = decoded(VGPU)
    assert all(p["soldOut"] is True for c in cards_of(payload) for p in c["productGroup"]["products"])
    assert {"rs-2000-vgpu-7", "rs-4000-vgpu-14"} <= set(by_id)


def test_cards_without_a_product_and_other_blocks_are_ignored(by_id):
    def add_noise(payload):
        payload["data"]["$teasers"] = {"cards": [{"title": "Why netcup?", "text": "Because."}, "loose string"]}
        payload["state"]["$sfaq"] = [{"cards": []}]

    payload, _ = fetch_with(VPS, add_noise)
    assert [i["id"] for i in payload["instances"]] == list(EXPECTED)


def test_a_new_plan_with_readable_specs_is_picked_up():
    def add_plan(payload):
        cards = next(v for v in payload["data"].values() if isinstance(v, dict) and "content" in v)["content"][0]["cards"]
        new = copy.deepcopy(card(payload, "VPS 8000 G12.5"))
        new["title"] = "VPS 16000 G12.5"
        set_feature({"cards": [new]}, "VPS 16000 G12.5", 0, "24 vCore", " (x86)")
        set_feature({"cards": [new]}, "VPS 16000 G12.5", 2, "2 TB", "SSD")
        for row in new["productGroup"]["products"]:
            row["name"] = row["name"].replace("VPS 8000", "VPS 16000")
            row["price"] = 99.5
        cards.append(new)

    payload, _ = fetch_with(VPS, add_plan)
    new = {i["id"]: i for i in payload["instances"]}["vps-16000-g12-5"]
    assert (new["vcpu"], new["ram_gb"], new["disk_gb"], new["price_monthly"]) == (24, 64, 2048, 100.0)
    assert "unknown_plan_codes" not in payload


# --- IPv4 option ------------------------------------------------------------


def test_ipv4_price_comes_from_the_product_page_not_from_a_constant(by_id):
    def reprice(payload):
        for option in variant(payload, 8144)["networkingConfiguration"]:
            if option["option"] == "ipv4_ipv6":
                option["price"] = 0.75

    payload, _ = fetch_with(VPS_PRODUCT, reprice)
    got = {i["id"]: i for i in payload["instances"]}
    # every plan of the x86 VPS line moves, no other line does
    assert got["vps-500-g12-5"]["price_monthly"] == 8.23
    assert got["vps-8000-g12-5"]["price_monthly"] == 65.09
    assert got["vps-500-arm-g12-5"] == by_id["vps-500-arm-g12-5"]
    assert got["vps-lite-2-g12-5s"] == by_id["vps-lite-2-g12-5s"]


def test_the_cheaper_networking_options_are_not_used():
    options = variant(decoded(VPS_PRODUCT), 8144)["networkingConfiguration"]
    assert {o["option"]: o["price"] for o in options} == {"ipv4_ipv6": 0.5, "ipv6_only": 0, "cloud_vlan_only": 0}
    assert netcup.parse_ipv4_surcharge(
        decoded(VPS_PRODUCT), {"id": 8144, "name": "VPS 500 G12.5 iv 1M EU", "price": 7.48, "includedIpv4": 0}, VPS_PRODUCT
    ) == 0.5


def test_product_page_states_the_overview_price_as_net():
    # gross 8.90 incl. 19% VAT, net 7.48 - the overview card carries 7.48
    row = variant(decoded(VPS_PRODUCT), 8144)
    assert (row["price"], row["netPrice"]) == (8.9, 7.48)
    assert product(decoded(VPS), "VPS 500 G12.5", "VPS 500 G12.5 iv 1M EU")["price"] == 7.48


def test_overview_price_that_is_not_the_net_price_raises():
    def gross(payload):
        product(payload, "VPS 500 G12.5", "VPS 500 G12.5 iv 1M EU")["price"] = 8.9

    fails_with(VPS, gross, "not the net price 7.48")


def test_a_line_with_ipv4_included_requests_no_product_page():
    def include_ipv4(payload):
        for c in cards_of(payload):
            for row in c["productGroup"]["products"]:
                row["includedIpv4"] = 1

    payload, site = fetch_with(ARM, include_ipv4)
    assert ARM_PRODUCT not in site.calls and len(site.calls) == 8
    assert {i["id"]: i for i in payload["instances"]}["vps-500-arm-g12-5"]["price_monthly"] == 7.48


@pytest.mark.parametrize("value", [2, True, "0"])
def test_unexpected_included_ipv4_raises(value):
    def mutate(payload):
        product(payload, "VPS 500 G12.5", "VPS 500 G12.5 iv 1M EU")["includedIpv4"] = value

    fails_with(VPS, mutate, "includedIpv4")


def unstate_ipv4(payload):
    """What the vGPU page has served since 2026-12-12: null instead of 1."""
    for c in cards_of(payload):
        for row in c["productGroup"]["products"]:
            row["includedIpv4"] = row["includedIpv6"] = None


def test_unstated_ipv4_without_a_networking_option_adds_nothing(by_id):
    payload, site = fetch_with(VGPU, unstate_ipv4)
    got = {i["id"]: i for i in payload["instances"]}
    for plan in ("rs-2000-vgpu-7", "rs-4000-vgpu-14"):
        assert got[plan] == by_id[plan]
    # unstated is a per-plan fact, so each plan's own page is asked
    assert site.calls[-2:] == [VGPU_7_PRODUCT, VGPU_14_PRODUCT]


def test_unstated_ipv4_uses_the_networking_option_when_the_page_sells_one(by_id):
    def mutate(payload):
        # the only plan of the page whose product page is recorded
        del next(v for v in payload["data"].values() if isinstance(v, dict) and "content" in v)["content"][0]["cards"][1:]
        product(payload, "VPS 500 G12.5", "VPS 500 G12.5 iv 1M EU")["includedIpv4"] = None

    payload, _ = fetch_with(VPS, mutate)
    assert {i["id"]: i for i in payload["instances"]}["vps-500-g12-5"] == by_id["vps-500-g12-5"]


def test_a_missing_networking_configuration_raises_when_ipv4_is_stated_as_not_included():
    def mutate(payload):
        variant(payload, 8144)["networkingConfiguration"] = None

    fails_with(VPS_PRODUCT, mutate, "has 0 'ipv4_ipv6' networking options")


def test_a_product_without_the_included_ipv4_field_raises():
    def mutate(payload):
        del product(payload, "VPS 500 G12.5", "VPS 500 G12.5 iv 1M EU")["includedIpv4"]

    fails_with(VPS, mutate, "has no includedIpv4")


def test_product_page_without_a_product_block_raises():
    def mutate(payload):
        for block in payload["data"].values():
            if isinstance(block, dict) and block.get("type") == "product":
                block["type"] = "page"

    fails_with(VPS_PRODUCT, mutate, "expected one product block .*, found 0")


def test_product_page_without_the_tracked_variant_raises():
    def mutate(payload):
        variant(payload, 8144)["additionalConfiguration"]["id"] = 1

    fails_with(VPS_PRODUCT, mutate, r"gives 0 IPv4 prices for 'VPS 500 G12.5 iv 1M EU' \(id 8144\)")


def test_product_page_without_the_ipv4_option_raises():
    def mutate(payload):
        row = variant(payload, 8144)
        row["networkingConfiguration"] = [o for o in row["networkingConfiguration"] if o["option"] != "ipv4_ipv6"]

    fails_with(VPS_PRODUCT, mutate, "has 0 'ipv4_ipv6' networking options")


@pytest.mark.parametrize("price", ["0.5", None, -0.5, True])
def test_unreadable_ipv4_price_raises(price):
    def mutate(payload):
        variant(payload, 8144)["networkingConfiguration"][0]["price"] = price

    fails_with(VPS_PRODUCT, mutate, "ipv4_ipv6 price")


def test_missing_net_price_on_the_product_page_raises():
    def mutate(payload):
        del variant(payload, 8144)["netPrice"]

    fails_with(VPS_PRODUCT, mutate, "netPrice")


@pytest.mark.parametrize("full_url", [
    "/en/product/vps-500-g12.5-iv-1m-eu",
    "https://example.com/en/server/vps/x",
    "/de/server/vps/vps-500-g12.5-iv-24m-eu",
    "/en/server/../product/vps-500-g12.5-iv-1m-eu",
    "/en/server/vps/x?next=/en/product/y",
    "/en/server/",
    None,
])
def test_product_link_outside_en_server_is_not_followed(full_url):
    def mutate(payload):
        product(payload, "VPS 500 G12.5", "VPS 500 G12.5 iv 1M EU")["fullUrl"] = full_url

    site = fails_with(VPS, mutate, "expected a page under /en/server/")
    assert site.calls == [LITE, LITE_PRODUCT, VPS]


# --- spec lines -------------------------------------------------------------


def specs(lines: list[tuple], line: netcup.ProductLine = netcup.LINES[1]) -> dict:
    features = [{"highlightedText": h, "description": d} for h, d in lines]
    return netcup.parse_specs({"features": features}, "Test plan", line)


def test_spec_lines_as_the_five_pages_render_them():
    lite, vps, arm, root, vgpu = netcup.LINES
    assert specs([("1", "vCore (x86)\n"), ("1 GB", "RAM"), ("30 GB", "SSD")], lite) == {
        "vcpu": 1, "ram_gb": 1, "disk_gb": 30, "disk_type": "ssd"}
    assert specs([("2 vCore", " (x86)"), ("4 GB", "RAM"), ("64 GB", "SSD"), (None, "Traffic included")], vps) == {
        "vcpu": 2, "ram_gb": 4, "disk_gb": 64, "disk_type": "ssd"}
    assert specs([("16 vCore", "(ARM64)"), ("64 GB", "RAM"), ("1 TB", "NVMe")], arm) == {
        "vcpu": 16, "ram_gb": 64, "disk_gb": 1024, "disk_type": "nvme"}
    assert specs([(None, "AMD EPYC™ 9645 or 9655"), ("20", "dedicated cores\n"), ("96 GB\n", "RAM\n"),
                  ("1,5 TB\n", "NVMe\n")], root) == {"vcpu": 20, "ram_gb": 96, "disk_gb": 1536, "disk_type": "nvme"}
    assert specs([(None, "NVIDIA™ H200"), (None, "7 GB VRAM (dedicated)"), (None, "AMD EPYC™ 9535"),
                  (None, "8 vCore (dedicated)"), (None, "16 GB DDR5 RAM (ECC)"), (None, "512 GB NVMe SSD"),
                  (None, "Location: Nuremberg, Germany")], vgpu) == {
        "vcpu": 8, "ram_gb": 16, "disk_gb": 512, "disk_type": "nvme", "gpu": "NVIDIA H200", "vram_gb": 7}


@pytest.mark.parametrize("lines, match", [
    ([("2 vCores", "(x86)"), ("4 GB", "RAM"), ("64 GB", "SSD")], "0 CPU lines"),
    ([("up to 2 vCore", "(x86)"), ("4 GB", "RAM"), ("64 GB", "SSD")], "0 CPU lines"),
    ([("2 vCore", "(x86)"), ("2 vCore", "(x86)"), ("4 GB", "RAM"), ("64 GB", "SSD")], "2 CPU lines"),
    ([("2 vCore", "(x86)"), ("4096 MB", "RAM"), ("64 GB", "SSD")], "0 RAM lines"),
    ([("2 vCore", "(x86)"), ("4 GB", "RAM"), ("8 GB", "RAM"), ("64 GB", "SSD")], "2 RAM lines"),
    ([("2 vCore", "(x86)"), ("4 GB", "RAM")], "0 disk lines"),
    ([("2 vCore", "(x86)"), ("4 GB", "RAM"), ("64 GB", "HDD")], "0 disk lines"),
    ([("2 vCore", "(x86)"), ("4 GB", "RAM"), ("64 GB", "SSD"), ("1 TB", "NVMe")], "2 disk lines"),
    ([("2 vCore", "(x86)"), ("4 GB", "RAM"), ("1,5 GB", "SSD")], "fractional disk size"),
    ([("2 vCore", "(x86)"), ("4 GB", "RAM"), ("1,024 TB", "SSD")], "0 disk lines"),
    ([("0 vCore", "(x86)"), ("4 GB", "RAM"), ("64 GB", "SSD")], "zero spec"),
    ([("2 vCore", "(ARM64)"), ("4 GB", "RAM"), ("64 GB", "SSD")], "says 'ARM64' cores, expected 'x86'"),
    ([("2", "dedicated cores"), ("4 GB", "RAM"), ("64 GB", "SSD")], "says 'dedicated' cores, expected 'x86'"),
])
def test_unexpected_spec_lines_raise(lines, match):
    with pytest.raises(common.FetchError, match=match):
        specs(lines)


def test_gpu_line_needs_model_and_vram():
    vgpu = netcup.LINES[4]
    base = [(None, "8 vCore (dedicated)"), (None, "16 GB DDR5 RAM (ECC)"), (None, "512 GB NVMe SSD")]
    with pytest.raises(common.FetchError, match="0 GPU lines"):
        specs(base + [(None, "7 GB VRAM (dedicated)")], vgpu)
    with pytest.raises(common.FetchError, match="0 VRAM lines"):
        specs(base + [(None, "NVIDIA™ H200")], vgpu)


def test_missing_or_malformed_feature_list_raises():
    with pytest.raises(common.FetchError, match="no feature list"):
        netcup.parse_specs({"features": []}, "Test plan", netcup.LINES[1])
    with pytest.raises(common.FetchError, match="malformed feature entry"):
        netcup.parse_specs({"features": ["2 vCore"]}, "Test plan", netcup.LINES[1])
    with pytest.raises(common.FetchError, match="non-text feature entry"):
        specs([(2, "vCore (x86)")])


def test_spec_change_on_a_page_fails_the_whole_fetch():
    fails_with(ROOT_SERVER, lambda p: set_feature(p, "RS 500 G12.5", 1, "2", "cores"), "'RS 500 G12.5' has 0 CPU lines")
    fails_with(ARM, lambda p: set_feature(p, "VPS 500 ARM G12.5", 0, "2 vCore", "(x86)"), "expected 'ARM64'")


# --- product selection ------------------------------------------------------


def test_card_without_a_one_month_eu_product_raises():
    def drop(payload):
        group = card(payload, "VPS 1000 G12.5")["productGroup"]
        group["products"] = [p for p in group["products"] if p["name"] != "VPS 1000 G12.5 iv 1M EU"]

    fails_with(VPS, drop, "'VPS 1000 G12.5' has 0 products for the 1-month EU variant")


def test_two_one_month_eu_products_raise():
    def duplicate(payload):
        rows = products_of(payload, "VPS 1000 G12.5")
        rows.append(dict(product(payload, "VPS 1000 G12.5", "VPS 1000 G12.5 iv 1M EU"), price=1.0))

    fails_with(VPS, duplicate, "has 2 products for the 1-month EU variant")


def test_product_name_without_term_and_location_raises():
    def rename(payload):
        product(payload, "VPS 500 G12.5", "VPS 500 G12.5 iv 12M NUE")["name"] = "VPS 500 G12.5 iv Nuremberg"

    fails_with(VPS, rename, "cannot read term and location from product name 'VPS 500 G12.5 iv Nuremberg'")


def test_product_of_another_plan_on_a_card_raises():
    def rename(payload):
        product(payload, "VPS 500 G12.5", "VPS 500 G12.5 iv 12M NUE")["name"] = "VPS 1000 G12.5 iv 12M NUE"

    fails_with(VPS, rename, "card 'VPS 500 G12.5' lists a product named 'VPS 1000 G12.5 iv 12M NUE'")


def test_term_in_name_must_match_the_contract_period():
    def mutate(payload):
        product(payload, "VPS 500 G12.5", "VPS 500 G12.5 iv 1M EU")["minimumContractPeriod"] = 12

    fails_with(VPS, mutate, "'VPS 500 G12.5 iv 1M EU' has minimumContractPeriod 12")


@pytest.mark.parametrize("price", [None, "7.48", 0, -1, True])
def test_unreadable_price_raises(price):
    def mutate(payload):
        product(payload, "VPS 500 G12.5", "VPS 500 G12.5 iv 1M EU")["price"] = price

    fails_with(VPS, mutate, "'VPS 500 G12.5 iv 1M EU'")


def test_card_without_products_raises():
    def empty(payload):
        card(payload, "RS 2000 vGPU 7")["productGroup"]["products"] = []

    fails_with(VGPU, empty, "'RS 2000 vGPU 7' lists no products")

    def no_group(payload):
        card(payload, "RS 2000 vGPU 7")["productGroup"] = None

    fails_with(VGPU, no_group, "neither a product nor a product group")


def test_single_product_with_a_broken_contract_period_raises():
    def mutate(payload):
        card(payload, "VPS pico G11.5s")["product"]["minimumContractPeriod"] = None

    fails_with(LITE, mutate, "minimumContractPeriod")


def test_card_without_title_raises():
    def mutate(payload):
        card(payload, "VPS 500 G12.5")["title"] = None

    fails_with(VPS, mutate, "has no title")


# --- page level -------------------------------------------------------------


def test_page_without_plan_cards_raises():
    def drop(payload):
        for block in payload["data"].values():
            if isinstance(block, dict) and "content" in block:
                block["content"] = [c for c in block["content"] if "cards" not in c]

    site = fails_with(ROOT_SERVER, drop, "no product cards found in https://www.netcup.com/en/server/root-server")
    assert site.calls[-1] == ROOT_SERVER


def test_too_few_plans_fail_loudly():
    def keep_one(payload):
        for block in payload["data"].values():
            if isinstance(block, dict) and "content" in block:
                for content in block["content"]:
                    if "cards" in content:
                        del content["cards"][1:]

    # 25 plans minus six of the seven root servers
    fails_with(ROOT_SERVER, keep_one, "only 19 plans found, expected at least 20")


def test_plan_listed_twice_raises():
    def duplicate(payload):
        for block in payload["data"].values():
            if isinstance(block, dict) and "content" in block:
                for content in block["content"]:
                    if "cards" in content:
                        content["cards"].append(content["cards"][0])

    fails_with(VGPU, duplicate, r"plans listed more than once: \['rs-2000-vgpu-7'\]")


def test_upstream_error_propagates():
    def gone(url, headers=None):
        raise common.FetchError(f"GET {url} failed: HTTP Error 404: Not Found")

    with pytest.raises(common.FetchError, match="404"):
        netcup.fetch(common.Context(prices_dir=ROOT / "prices", http_get_text=gone))


# --- payload decoding -------------------------------------------------------


def nuxt(table) -> str:
    return f'<script type="application/json" id="__NUXT_DATA__">{json.dumps(table)}</script>'


def test_decode_resolves_references_wrappers_and_constants():
    table = [
        ["ShallowReactive", 1],
        {"data": 2, "list": 6, "missing": -1, "once": 9, "same": 3},
        ["Reactive", 3],
        {"name": 4, "price": 5, "nothing": 8},
        "VPS 500 G12.5 iv 1M EU",
        7.48,
        [5, 4, -2, 7],
        False,
        None,
        ["Set", 4],
    ]
    out = netcup.decode_nuxt_payload(nuxt(table), "test")
    assert out == {
        "data": {"name": "VPS 500 G12.5 iv 1M EU", "price": 7.48, "nothing": None},
        "list": [7.48, "VPS 500 G12.5 iv 1M EU", None, False],
        "missing": None,
        "once": None,
        "same": {"name": "VPS 500 G12.5 iv 1M EU", "price": 7.48, "nothing": None},
    }
    assert out["data"] is out["same"]


def test_decode_survives_a_cyclic_payload():
    out = netcup.decode_nuxt_payload(nuxt([{"self": 0, "items": 1}, [0]]), "test")
    assert out["self"] is out and out["items"][0] is out
    with pytest.raises(common.FetchError, match="no product cards"):
        netcup.find_product_cards(out, "test")


def test_decode_reads_the_escaped_fixture_payload():
    payload = decoded(VPS)
    assert payload["path"] == "/en/server/vps"
    assert product(payload, "VPS 500 G12.5", "VPS 500 G12.5 iv 1M EU")["fullUrl"] == (
        "/en/server/vps/vps-500-g12.5-iv-24m-eu#vps-500-g12.5-iv-1m-eu"
    )
    # the test helper's encoder round-trips what the decoder produced
    assert netcup.decode_nuxt_payload(page(payload), "test") == payload


@pytest.mark.parametrize("html, match", [
    ("<html><body>Maintenance</body></html>", "expected one __NUXT_DATA__ script .*, found 0"),
    (nuxt([{}]) + nuxt([{}]), "found 2"),
    ('<script id="__NUXT_DATA__">[{"a": </script>', "not valid JSON"),
    (nuxt({"data": 1}), "not a non-empty array"),
    (nuxt([]), "not a non-empty array"),
    (nuxt([{"a": 5}]), "reference 5 points outside the payload"),
    (nuxt([{"a": "1"}]), "malformed reference '1'"),
    (nuxt([[True]]), "malformed reference True"),
])
def test_undecodable_payload_raises(html, match):
    with pytest.raises(common.FetchError, match=match):
        netcup.decode_nuxt_payload(html, "https://www.netcup.com/en/server/vps")


def test_page_without_payload_fails_the_fetch():
    site = Site({ARM: "<html><body>Maintenance</body></html>"})
    with pytest.raises(common.FetchError, match="__NUXT_DATA__ script in https://www.netcup.com/en/server/arm-server"):
        site.fetch()


def test_plan_id_matches_the_ids_of_the_price_file():
    assert netcup.plan_id("VPS 500 G12.5") == "vps-500-g12-5"
    assert netcup.plan_id("VPS pico G11.5s") == "vps-pico-g11-5s"
    assert netcup.plan_id("VPS 1000 ARM G12.5") == "vps-1000-arm-g12-5"
    assert netcup.plan_id("RS 2000 vGPU 7") == "rs-2000-vgpu-7"
