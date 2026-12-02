"""Contabo fetcher, driven by responses recorded from contabo.com on 2026-12-02.

``contabo_vps.html`` / ``contabo_vps_performance.html`` are the two pricing
pages cut down to the document start and the plan cards (all six of the desktop
grid plus the first card of the mobile grid, which repeats a product id); every
cut is marked ``<!-- [fixture: trimmed] -->``. ``contabo_products.json`` holds
the twelve ``/en/catalog/product`` answers verbatim, keyed by product id.
"""

import copy
import json
from pathlib import Path

import jsonschema
import pytest

from scripts.fetchers import common, contabo

ROOT = Path(__file__).parent.parent
FIXTURES = Path(__file__).parent / "fixtures"
SCHEMA = json.loads((ROOT / "prices" / "schema.json").read_text())

PAGES = {
    contabo.PAGE_URLS[0]: (FIXTURES / "contabo_vps.html").read_text(encoding="utf-8"),
    contabo.PAGE_URLS[1]: (FIXTURES / "contabo_vps_performance.html").read_text(encoding="utf-8"),
}
PRODUCTS = json.loads((FIXTURES / "contabo_products.json").read_text(encoding="utf-8"))
ID_BY_SLUG = {product["slug"]: product_id for product_id, product in PRODUCTS.items()}

HAND_MAINTAINED_KEYS = {
    "load_balancer", "block_storage", "egress", "object_storage",
    "control_plane_cost", "notes", "vat_included", "primary_ip", "snapshots",
}


class FakeCtx(common.Context):
    """Context that serves the recorded pages and catalog products, and logs every URL."""

    def __init__(self, pages=None, products=None):
        self.pages = dict(PAGES if pages is None else pages)
        self.products = copy.deepcopy(PRODUCTS if products is None else products)
        self.urls = []
        super().__init__(
            prices_dir=ROOT / "prices",
            http_get_text=self._text,
            http_get_json=self._json,
            http_post_json=self._refuse,
        )

    def _text(self, url, headers=None):
        self.urls.append(url)
        return self.pages[url]

    def _json(self, url, headers=None):
        self.urls.append(url)
        prefix = contabo.PRODUCT_URL.format(product_id="")
        assert url.startswith(prefix), url
        return self.products[url[len(prefix):]]

    def _refuse(self, *args, **kwargs):
        raise AssertionError("the contabo fetcher must not POST")


def page_with(*product_ids):
    """A minimal pricing page carrying the given product ids."""
    cards = "".join(
        f'<astro-price-client data-entity-type="product" data-product-id="{pid}"></astro-price-client>'
        for pid in product_ids
    )
    return f"<!DOCTYPE html><html><body>{cards}</body></html>"


def mutated(slug, change):
    """The recorded products with ``change(product)`` applied to the one named ``slug``."""
    products = copy.deepcopy(PRODUCTS)
    change(products[ID_BY_SLUG[slug]])
    return products


def spec_item(product, kind):
    return next(item for item in product["specsCollection"]["items"] if item["type"] == kind)


def set_spec(kind, title):
    def change(product):
        spec_item(product, kind)["title"] = title
    return change


def by_id(payload):
    return {inst["id"]: inst for inst in payload["instances"]}


# --- happy path -------------------------------------------------------------


def test_fixture_reproduces_the_twelve_tracked_plans_in_order():
    payload = contabo.fetch(FakeCtx())

    assert [inst["id"] for inst in payload["instances"]] == [
        "cloud-vps-core-4", "cloud-vps-core-6", "cloud-vps-core-8",
        "cloud-vps-core-12", "cloud-vps-core-16", "cloud-vps-core-18",
        "cloud-vps-plus-4", "cloud-vps-plus-6", "cloud-vps-plus-8",
        "cloud-vps-plus-12", "cloud-vps-plus-16", "cloud-vps-plus-18",
    ]
    assert payload["unknown_plan_codes"] == []


def test_exact_instances_with_field_order_of_the_price_file():
    instances = by_id(contabo.fetch(FakeCtx()))

    assert instances["cloud-vps-core-4"] == {
        "id": "cloud-vps-core-4", "name": "Cloud VPS 4", "vcpu": 4, "ram_gb": 8, "disk_gb": 100,
        "price_monthly": 5.5, "disk_type": "ssd", "price_hourly": 0.0075, "currency": "EUR",
        "architecture": "x86", "location": "eu",
    }
    assert instances["cloud-vps-plus-18"] == {
        "id": "cloud-vps-plus-18", "name": "Cloud VPS Plus 18", "vcpu": 18, "ram_gb": 96, "disk_gb": 900,
        "price_monthly": 99, "disk_type": "nvme", "price_hourly": 0.1356, "currency": "EUR",
        "architecture": "x86", "location": "eu",
    }
    # key order is what keeps the first automated PR free of reordering noise
    assert list(instances["cloud-vps-core-4"]) == [
        "id", "name", "vcpu", "ram_gb", "disk_gb", "price_monthly", "disk_type",
        "price_hourly", "currency", "architecture", "location",
    ]


@pytest.mark.parametrize("slug, vcpu, ram_gb, disk_gb, disk_type, monthly, hourly", [
    ("cloud-vps-core-4", 4, 8, 100, "ssd", 5.5, 0.0075),
    ("cloud-vps-core-6", 6, 12, 200, "ssd", 7.5, 0.0103),
    ("cloud-vps-core-8", 8, 24, 300, "ssd", 14, 0.0192),
    ("cloud-vps-core-12", 12, 48, 400, "ssd", 25, 0.0342),
    ("cloud-vps-core-16", 16, 64, 500, "ssd", 37, 0.0507),
    ("cloud-vps-core-18", 18, 96, 600, "ssd", 49, 0.0671),
    ("cloud-vps-plus-4", 4, 8, 150, "nvme", 13.5, 0.0185),
    ("cloud-vps-plus-6", 6, 12, 300, "nvme", 19, 0.026),
    ("cloud-vps-plus-8", 8, 24, 450, "nvme", 35, 0.0479),
    ("cloud-vps-plus-12", 12, 48, 600, "nvme", 59, 0.0808),
    ("cloud-vps-plus-16", 16, 64, 750, "nvme", 79, 0.1082),
    ("cloud-vps-plus-18", 18, 96, 900, "nvme", 99, 0.1356),
])
def test_specs_and_prices_per_plan(slug, vcpu, ram_gb, disk_gb, disk_type, monthly, hourly):
    inst = by_id(contabo.fetch(FakeCtx()))[slug]

    assert (inst["vcpu"], inst["ram_gb"], inst["disk_gb"], inst["disk_type"]) == (vcpu, ram_gb, disk_gb, disk_type)
    assert inst["price_monthly"] == monthly
    assert inst["price_hourly"] == hourly
    # an integral upstream price must stay an integer, as in the hand-maintained file
    assert type(inst["price_monthly"]) is type(monthly)


def test_payload_validates_against_schema():
    payload = contabo.fetch(FakeCtx())

    jsonschema.validate(payload, SCHEMA)
    instance_schema = {**SCHEMA["$defs"]["instance"], "$defs": SCHEMA["$defs"]}
    for inst in payload["instances"]:
        jsonschema.validate(inst, instance_schema)
        assert inst["disk_type"] in SCHEMA["$defs"]["instance"]["properties"]["disk_type"]["enum"]
        assert inst["architecture"] in SCHEMA["$defs"]["instance"]["properties"]["architecture"]["enum"]
        assert inst["currency"] == "EUR"
        assert "category" not in inst  # the hand-maintained file never carried one


def test_hourly_price_is_monthly_over_730_hours():
    for inst in contabo.fetch(FakeCtx())["instances"]:
        assert inst["price_hourly"] == round(inst["price_monthly"] / 730, 4)
        assert abs(inst["price_hourly"] * common.HOURS_PER_MONTH - inst["price_monthly"]) < 0.05


def test_payload_owns_only_fetcher_keys():
    payload = contabo.fetch(FakeCtx())

    assert set(payload) == {
        "provider", "fetched_at", "source", "source_url", "manual", "instances", "unknown_plan_codes",
    }
    assert set(payload) <= common.FETCHER_OWNED_KEYS
    assert not set(payload) & HAND_MAINTAINED_KEYS
    assert "gpu_instances" not in payload  # prices/contabo.json has none
    assert payload["provider"] == "contabo"
    assert payload["manual"] is False
    assert payload["source_url"] == "https://contabo.com/en/vps/"
    assert payload["fetched_at"].endswith("Z")


def test_merge_keeps_the_hand_maintained_blocks():
    existing = {
        "provider": "contabo", "manual": True, "vat_included": False,
        "instances": [], "load_balancer": {"price_monthly": 0},
        "egress": {"free_tb": "unlimited", "price_per_gb": 0},
    }

    merged = common.merge_price_file(existing, contabo.fetch(FakeCtx()))

    assert merged["load_balancer"] == {"price_monthly": 0}
    assert merged["egress"] == {"free_tb": "unlimited", "price_per_gb": 0}
    assert merged["vat_included"] is False
    assert merged["manual"] is False
    assert len(merged["instances"]) == 12


# --- requests ---------------------------------------------------------------


def test_two_page_requests_then_one_catalog_request_per_product():
    ctx = FakeCtx()
    contabo.fetch(ctx)

    assert ctx.urls[:2] == list(contabo.PAGE_URLS)
    assert ctx.urls[2:] == [contabo.PRODUCT_URL.format(product_id=pid) for pid in PRODUCTS]
    assert len(ctx.urls) == 14
    for url in ctx.urls:
        common._validate_fetch_url(url)  # every request stays on an allowed host


def test_product_ids_repeated_on_a_page_are_requested_once():
    html = PAGES[contabo.PAGE_URLS[0]]
    first = "nBVNdNrsVVaGY1EVksKU5"
    # price element + button of the desktop card, and again in the mobile grid
    assert html.count(f'data-product-id="{first}"') == 4

    ids = contabo.discover_product_ids(html, contabo.PAGE_URLS[0])

    assert ids.count(first) == 1
    assert ids == list(PRODUCTS)[:6]


def test_a_product_listed_on_both_pages_is_requested_once():
    pages = {
        contabo.PAGE_URLS[0]: PAGES[contabo.PAGE_URLS[0]],
        contabo.PAGE_URLS[1]: PAGES[contabo.PAGE_URLS[1]] + page_with(ID_BY_SLUG["cloud-vps-core-4"]),
    }
    ctx = FakeCtx(pages=pages)

    payload = contabo.fetch(ctx)

    assert len(ctx.urls) == 14
    assert len(payload["instances"]) == 12


def test_product_ids_are_discovered_not_hardcoded():
    """A re-created product gets a new CMS id; the plan must still be found."""
    products = copy.deepcopy(PRODUCTS)
    old_id = ID_BY_SLUG["cloud-vps-core-4"]
    product = products.pop(old_id)
    product["sys"]["id"] = "NewId0123456789abcdef"
    products["NewId0123456789abcdef"] = product
    pages = {url: html.replace(old_id, "NewId0123456789abcdef") for url, html in PAGES.items()}

    payload = contabo.fetch(FakeCtx(pages=pages, products=products))

    assert by_id(payload)["cloud-vps-core-4"]["price_monthly"] == 5.5
    assert len(payload["instances"]) == 12


# --- price rules ------------------------------------------------------------


def test_price_is_the_one_month_list_price_not_the_card_price():
    """Term discounts and the 1-month setup fee are in the answer and must not leak in."""
    product = PRODUCTS[ID_BY_SLUG["cloud-vps-core-4"]]
    periods = {p["length"]: p for p in product["periods"]}
    assert periods[1]["setup"]["EUR"] == 2
    assert periods[24]["discount"]["EUR"] == 26.4  # 24 x 5.50 x 20 %: the 4.40 on the card

    inst = by_id(contabo.fetch(FakeCtx()))["cloud-vps-core-4"]

    assert inst["price_monthly"] == product["price"]["EUR"] == 5.5


def test_upstream_price_change_is_picked_up():
    def change(product):
        product["price"]["EUR"] = 6.25

    inst = by_id(contabo.fetch(FakeCtx(products=mutated("cloud-vps-core-4", change))))["cloud-vps-core-4"]

    assert inst["price_monthly"] == 6.25
    assert inst["price_hourly"] == 0.0086


def test_previous_price_not_above_price_is_not_a_promotion():
    def change(product):
        product["previousPrice"] = {"EUR": 5.5, "USD": 6.6, "GBP": 5.4}

    inst = by_id(contabo.fetch(FakeCtx(products=mutated("cloud-vps-core-4", change))))["cloud-vps-core-4"]

    assert inst["price_monthly"] == 5.5


# --- disk rule --------------------------------------------------------------


def test_dual_storage_plans_take_the_ssd_option():
    product = PRODUCTS[ID_BY_SLUG["cloud-vps-core-6"]]
    assert spec_item(product, "storage")["title"] == "200GB SSD / 100GB NVMe"

    inst = by_id(contabo.fetch(FakeCtx()))["cloud-vps-core-6"]

    assert (inst["disk_gb"], inst["disk_type"]) == (200, "ssd")


def test_storage_title_with_trailing_space_is_read():
    product = PRODUCTS[ID_BY_SLUG["cloud-vps-plus-8"]]
    assert spec_item(product, "storage")["title"] == "450 GB NVMe "

    inst = by_id(contabo.fetch(FakeCtx()))["cloud-vps-plus-8"]

    assert (inst["disk_gb"], inst["disk_type"]) == (450, "nvme")


# --- skip rules / unknown_plan_codes ----------------------------------------


def add_product(products, pages, product_id, source_slug, **fields):
    """Add a copy of a recorded product under a new id and put it on the first page."""
    product = copy.deepcopy(PRODUCTS[ID_BY_SLUG[source_slug]])
    product["sys"]["id"] = product_id
    product.update(fields)
    products[product_id] = product
    pages[contabo.PAGE_URLS[0]] += page_with(product_id)
    return product


def test_new_tier_of_a_tracked_line_with_readable_specs_is_included():
    products, pages = copy.deepcopy(PRODUCTS), dict(PAGES)
    product = add_product(products, pages, "NewTier24", "cloud-vps-core-18",
                          slug="cloud-vps-core-24", title="Cloud VPS 24")
    spec_item(product, "cpu")["title"] = "24 vCPU Cores"
    spec_item(product, "ram")["title"] = "128 GB RAM"
    spec_item(product, "storage")["title"] = "800GB SSD / 400GB NVMe"
    product["price"]["EUR"] = 65

    payload = contabo.fetch(FakeCtx(pages=pages, products=products))

    assert [inst["id"] for inst in payload["instances"]][5:8] == [
        "cloud-vps-core-18", "cloud-vps-core-24", "cloud-vps-plus-4",
    ]
    assert by_id(payload)["cloud-vps-core-24"] == {
        "id": "cloud-vps-core-24", "name": "Cloud VPS 24", "vcpu": 24, "ram_gb": 128, "disk_gb": 800,
        "price_monthly": 65, "disk_type": "ssd", "price_hourly": 0.089, "currency": "EUR",
        "architecture": "x86", "location": "eu",
    }
    assert payload["unknown_plan_codes"] == []


def test_new_tier_with_unreadable_specs_is_reported_not_guessed():
    products, pages = copy.deepcopy(PRODUCTS), dict(PAGES)
    product = add_product(products, pages, "NewTier24", "cloud-vps-core-18", slug="cloud-vps-core-24")
    spec_item(product, "cpu")["title"] = "Up to 24 vCPU"

    payload = contabo.fetch(FakeCtx(pages=pages, products=products))

    assert "cloud-vps-core-24" not in by_id(payload)
    assert payload["unknown_plan_codes"] == ["cloud-vps-core-24"]
    assert len(payload["instances"]) == 12


@pytest.mark.parametrize("fields", [
    {"slug": "cloud-vds-s", "type": "vds"},              # another product type on the page
    {"slug": "cloud-vps-core-4-windows"},                # vps, but not a plan of a tracked line
    {"slug": "storage-vps-10"},                          # a line without a disk rule
    {"slug": "cloud-vps-core-30", "type": "bundle"},     # tracked-looking slug, other type
])
def test_products_outside_the_tracked_lines_are_reported_not_published(fields):
    products, pages = copy.deepcopy(PRODUCTS), dict(PAGES)
    add_product(products, pages, "Other123", "cloud-vps-core-4", **fields)

    payload = contabo.fetch(FakeCtx(pages=pages, products=products))

    assert fields["slug"] not in by_id(payload)
    assert payload["unknown_plan_codes"] == [fields["slug"]]
    assert len(payload["instances"]) == 12


def test_a_plan_gone_from_the_pages_is_dropped_without_failing():
    removed = ID_BY_SLUG["cloud-vps-plus-18"]
    pages = {url: html.replace(f'data-product-id="{removed}"', "data-removed") for url, html in PAGES.items()}

    payload = contabo.fetch(FakeCtx(pages=pages))

    assert len(payload["instances"]) == 11
    assert "cloud-vps-plus-18" not in by_id(payload)


# --- FetchError paths -------------------------------------------------------


def test_page_without_product_ids_raises():
    pages = {**PAGES, contabo.PAGE_URLS[1]: "<html><body><h1>Cloud VPS</h1></body></html>"}

    with pytest.raises(common.FetchError, match=r"no data-product-id on .*/en/vps-performance/ \(page layout changed"):
        contabo.fetch(FakeCtx(pages=pages))


def test_cloudflare_challenge_page_is_named_as_such():
    challenge = "<!DOCTYPE html><html><head><title>Just a moment...</title></head><body></body></html>"
    ctx = FakeCtx(pages={**PAGES, contabo.PAGE_URLS[0]: challenge})

    with pytest.raises(common.FetchError, match="Cloudflare challenge page"):
        contabo.fetch(ctx)
    assert ctx.urls == [contabo.PAGE_URLS[0]]  # nothing else is requested


@pytest.mark.parametrize("bad_id", ["", "abc&productId=x", "../admin", "a b", "x" * 65])
def test_malformed_product_id_never_reaches_a_url(bad_id):
    ctx = FakeCtx(pages={**PAGES, contabo.PAGE_URLS[0]: page_with(bad_id)})

    with pytest.raises(common.FetchError, match="unexpected product id"):
        contabo.fetch(ctx)
    assert ctx.urls == [contabo.PAGE_URLS[0]]


def test_too_many_products_on_the_pages_raises_before_any_catalog_request():
    ids = [f"Product{n:02d}" for n in range(contabo.MAX_PRODUCTS + 1)]
    ctx = FakeCtx(pages={contabo.PAGE_URLS[0]: page_with(*ids[:13]), contabo.PAGE_URLS[1]: page_with(*ids[13:])})

    with pytest.raises(common.FetchError, match="25 products on the pricing pages"):
        contabo.fetch(ctx)
    assert ctx.urls == list(contabo.PAGE_URLS)


def test_catalog_request_failure_is_reported_with_the_product_id():
    class Failing(FakeCtx):
        def _json(self, url, headers=None):
            raise common.FetchError(f"GET {url} failed: Expecting value: line 1 column 1 (char 0)")

    with pytest.raises(common.FetchError, match="catalog request for product nBVNdNrsVVaGY1EVksKU5 failed"):
        contabo.fetch(Failing())


@pytest.mark.parametrize("answer", [
    [],
    "<!DOCTYPE html>",
    {"error": "not found"},
    {"__typename": "Product", "sys": {"id": "someOtherProduct"}, "slug": "cloud-vps-core-4"},
])
def test_catalog_answer_that_is_not_the_requested_product_raises(answer):
    products = copy.deepcopy(PRODUCTS)
    products[ID_BY_SLUG["cloud-vps-core-4"]] = answer

    with pytest.raises(common.FetchError, match="is not that product"):
        contabo.fetch(FakeCtx(products=products))


@pytest.mark.parametrize("slug", [None, "", 7])
def test_product_without_slug_raises(slug):
    def change(product):
        product["slug"] = slug

    with pytest.raises(common.FetchError, match="has no slug"):
        contabo.fetch(FakeCtx(products=mutated("cloud-vps-core-4", change)))


def test_two_products_with_the_same_slug_raise():
    def change(product):
        product["slug"] = "cloud-vps-core-6"

    with pytest.raises(common.FetchError, match="share the slug 'cloud-vps-core-6'"):
        contabo.fetch(FakeCtx(products=mutated("cloud-vps-core-8", change)))


@pytest.mark.parametrize("change, message", [
    (lambda p: p.pop("price"), "no EUR price"),
    (lambda p: p.update(price=5.5), "no EUR price"),
    (lambda p: p["price"].pop("EUR"), "no EUR price"),          # unknown currency set
    (lambda p: p["price"].update(EUR="5,50"), "unparseable EUR price"),
    (lambda p: p["price"].update(EUR=None), "unparseable EUR price"),
    (lambda p: p["price"].update(EUR=True), "unparseable EUR price"),
    (lambda p: p["price"].update(EUR=0), "unparseable EUR price"),
    (lambda p: p["price"].update(EUR=-1), "unparseable EUR price"),
    (lambda p: p.update(previousPrice={"EUR": 6.5, "USD": 7.8, "GBP": 6.4}), "not publishing a promotional price"),
    (lambda p: p.update(previousPrice=6.5), "unexpected previousPrice"),
    (lambda p: p.update(previousPrice={"USD": 7.8}), "unexpected previousPrice"),
    (lambda p: p.pop("periods"), "no billing periods"),
    (lambda p: p.update(periods=[x for x in p["periods"] if x["length"] != 1]), "not offered on a 1-month term"),
    (lambda p: p.update(title=None), "no title"),
    (lambda p: p.update(title="  "), "no title"),
    (lambda p: p.pop("specsCollection"), "no specsCollection.items"),
    (lambda p: p.update(specsCollection={"total": 0, "items": None}), "no specsCollection.items"),
    (lambda p: p["specsCollection"].update(items=[i for i in p["specsCollection"]["items"] if i["type"] != "cpu"]),
     "expected exactly one 'cpu' spec"),
    (lambda p: p["specsCollection"]["items"].append({"title": "16 GB RAM", "type": "ram"}),
     "expected exactly one 'ram' spec"),
    (lambda p: spec_item(p, "storage").update(title=None), "expected exactly one 'storage' spec"),
    (set_spec("cpu", "4 Cores"), "unexpected cpu spec '4 Cores'"),
    (set_spec("cpu", "4-8 vCPU Cores"), "unexpected cpu spec"),
    (set_spec("cpu", "4.5 vCPU Cores"), "unexpected cpu spec"),
    (set_spec("ram", "8192 MB RAM"), "unexpected ram spec '8192 MB RAM'"),
    (set_spec("ram", "8 GB RAM (DDR5)"), "unexpected ram spec"),
    (set_spec("storage", "1 TB SSD"), "unexpected storage spec '1 TB SSD'"),
    (set_spec("storage", "100 GB HDD"), "unexpected storage spec"),
    (set_spec("storage", "100 GB SSD or 50 GB NVMe"), "unexpected storage spec"),
    (set_spec("storage", "50 GB NVMe"), "has no single ssd option"),
    (set_spec("storage", "100 GB SSD / 200 GB SSD"), "has no single ssd option"),
])
def test_unclear_field_on_a_tracked_plan_fails_the_run(change, message):
    with pytest.raises(common.FetchError, match=message) as excinfo:
        contabo.fetch(FakeCtx(products=mutated("cloud-vps-core-4", change)))
    assert "cloud-vps-core-4" in str(excinfo.value)


def test_plus_line_requires_its_nvme_option():
    with pytest.raises(common.FetchError, match="has no single nvme option"):
        contabo.fetch(FakeCtx(products=mutated("cloud-vps-plus-4", set_spec("storage", "300 GB SSD"))))


def test_floor_check_fails_loudly_when_most_plans_are_gone():
    keep = list(PRODUCTS)[:4] + list(PRODUCTS)[6:11]
    ctx = FakeCtx(pages={contabo.PAGE_URLS[0]: page_with(*keep[:4]), contabo.PAGE_URLS[1]: page_with(*keep[4:])})

    with pytest.raises(common.FetchError, match="only 9 readable plans"):
        contabo.fetch(ctx)


def test_floor_check_counts_only_readable_plans_and_names_the_rest():
    products = copy.deepcopy(PRODUCTS)
    for slug in ("cloud-vps-plus-4", "cloud-vps-plus-6", "cloud-vps-plus-8"):
        products[ID_BY_SLUG[slug]]["type"] = "vps-legacy"

    with pytest.raises(common.FetchError, match=r"only 9 readable plans .*cloud-vps-plus-4"):
        contabo.fetch(FakeCtx(products=products))
