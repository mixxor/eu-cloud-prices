import copy
import json
from pathlib import Path

import jsonschema
import pytest

from scripts.fetchers import common, metalstack

ROOT = Path(__file__).parent.parent
SCHEMA = json.loads((ROOT / "prices" / "schema.json").read_text())
FIXTURE = json.loads((Path(__file__).parent / "fixtures" / "metalstack_default_prices.json").read_text())
SPECS = json.loads((ROOT / "scripts" / "fetchers" / "data" / "metalstack_flavors.json").read_text())

HAND_MAINTAINED_KEYS = {
    "control_plane_cost", "infrastructure_type", "load_balancer", "block_storage",
    "egress", "object_storage", "public_ip", "features", "notes",
}


def make_ctx(response, calls=None):
    def post(url, body, headers=None):
        if calls is not None:
            calls.append((url, body, headers))
        return copy.deepcopy(response)

    def no_get(*args, **kwargs):
        raise AssertionError("metalstack must not issue GET requests")

    return common.Context(
        prices_dir=ROOT / "prices",
        http_get_json=no_get,
        http_get_text=no_get,
        http_post_json=post,
    )


def fetch(response):
    return metalstack.fetch(make_ctx(response))


def compute(name, amount=1.25, **overrides):
    entry = {
        "name": name,
        "unitAmountDecimal": amount,
        "currency": "eur",
        "unitLabel": "minute",
        "productType": "PRODUCT_TYPE_COMPUTE",
        "usageType": "USAGE_TYPE_METERED",
    }
    entry.update(overrides)
    return {k: v for k, v in entry.items() if v is not None}


def three_types(**overrides):
    """A minimal valid response; ``overrides`` replace fields of the n1-medium-x86 row."""
    return {"prices": [
        compute("n1-medium-x86", 1.25, **overrides),
        compute("c1-medium-x86", 1.916666667),
        compute("c1-large-x86", 2.916666667),
    ]}


# --- happy path on the recorded response -----------------------------------

def test_fixture_yields_the_three_tracked_machine_types_with_exact_values():
    payload = fetch(FIXTURE)

    shared = {
        "disk_gb": 894,
        "disk_type": "nvme",
        "currency": "EUR",
        "architecture": "x86",
        "location": "de-muc",
        "category": "metal",
        "offer": "k8s-node",
        "type": "bare-metal",
        "notes": "Dedicated bare-metal server, not shared VM",
    }
    assert payload["instances"] == [
        {"id": "n1-medium-x86", "name": "n1-medium-x86", "vcpu": 16, "ram_gb": 32,
         "price_hourly": 0.75, "price_monthly": 547.5, **shared},
        {"id": "c1-medium-x86", "name": "c1-medium-x86", "vcpu": 16, "ram_gb": 128,
         "price_hourly": 1.15, "price_monthly": 839.5, **shared},
        {"id": "c1-large-x86", "name": "c1-large-x86", "vcpu": 48, "ram_gb": 192,
         "price_hourly": 1.75, "price_monthly": 1277.5, **shared},
    ]
    assert payload["unknown_plan_codes"] == []


def test_instance_keys_keep_the_price_file_order():
    payload = fetch(FIXTURE)

    for inst in payload["instances"]:
        assert list(inst) == [
            "id", "name", "vcpu", "ram_gb", "disk_gb", "disk_type", "price_hourly",
            "price_monthly", "currency", "architecture", "location", "category", "offer", "type", "notes",
        ]


def test_payload_metadata():
    payload = fetch(FIXTURE)

    assert payload["provider"] == "metalstack"
    assert payload["manual"] is False
    assert payload["source"] == "https://api.metalstack.cloud/api.v1.PaymentService/GetDefaultPrices"
    assert payload["source_url"] == "https://metalstack.cloud/en/prices"
    assert payload["fetched_at"].endswith("Z")


def test_payload_owns_only_fetcher_keys():
    payload = fetch(FIXTURE)

    assert set(payload) == {
        "provider", "fetched_at", "source", "source_url", "manual", "instances", "unknown_plan_codes",
    }
    assert set(payload) <= common.FETCHER_OWNED_KEYS
    assert not set(payload) & HAND_MAINTAINED_KEYS


def test_payload_validates_against_schema():
    payload = fetch(FIXTURE)

    jsonschema.validate(payload, SCHEMA, format_checker=jsonschema.FormatChecker())
    instance_schema = {**SCHEMA["$defs"]["instance"], "$defs": SCHEMA["$defs"]}
    for inst in payload["instances"]:
        jsonschema.validate(inst, instance_schema)


def test_category_is_the_schema_enum_value_metal():
    category_enum = SCHEMA["$defs"]["instance"]["properties"]["category"]["enum"]

    for inst in fetch(FIXTURE)["instances"]:
        assert inst["category"] == "metal"
        assert inst["category"] in category_enum


def test_machines_are_sold_only_as_kubernetes_worker_nodes():
    offer_enum = SCHEMA["$defs"]["instance"]["properties"]["offer"]["enum"]

    for inst in fetch(FIXTURE)["instances"]:
        assert inst["offer"] == "k8s-node"
        assert inst["offer"] in offer_enum


def test_one_post_with_an_empty_body_to_an_allowed_host():
    calls = []

    metalstack.fetch(make_ctx(FIXTURE, calls))

    assert calls == [("https://api.metalstack.cloud/api.v1.PaymentService/GetDefaultPrices", {}, None)]
    assert "api.metalstack.cloud" in common.ALLOWED_HOSTS


# --- unit and month conversion ----------------------------------------------

def test_amount_is_euro_cents_per_minute():
    # the price page renders 1.25 / "minute" as "€0.75 / hour"
    [inst], _ = metalstack.parse_prices([compute("n1-medium-x86", 1.25)], SPECS)

    assert inst["price_hourly"] == 0.75


def test_truncated_per_minute_amounts_round_back_to_the_hourly_list_price():
    # 1.916666667 * 60 / 100 = 1.1500000002
    [inst], _ = metalstack.parse_prices([compute("c1-medium-x86", 1.916666667)], SPECS)

    assert inst["price_hourly"] == 1.15


def test_month_is_730_hours():
    for inst in fetch(FIXTURE)["instances"]:
        assert inst["price_monthly"] == round(inst["price_hourly"] * 730, 2)
        assert inst["price_monthly"] != round(inst["price_hourly"] * 720, 2)


# --- specs come from the map ------------------------------------------------

def test_specs_come_from_the_map_not_from_upstream():
    for inst in fetch(FIXTURE)["instances"]:
        spec = SPECS[inst["id"]]
        for key in ("name", "vcpu", "ram_gb", "disk_gb", "disk_type", "architecture",
                    "location", "category", "type", "notes"):
            assert inst[key] == spec[key]


def test_map_covers_every_named_machine_type_in_the_fixture():
    names = {
        metalstack._machine_type(p["name"])
        for p in FIXTURE["prices"]
        if p.get("productType") == "PRODUCT_TYPE_COMPUTE" and p.get("name")
    }

    assert names == set(SPECS) == {"n1-medium-x86", "c1-medium-x86", "c1-large-x86"}


def test_instances_follow_map_order_whatever_the_response_order():
    reversed_response = {"prices": list(reversed(FIXTURE["prices"]))}

    assert fetch(reversed_response)["instances"] == fetch(FIXTURE)["instances"]
    assert [i["id"] for i in fetch(FIXTURE)["instances"]] == list(SPECS)


# --- skip rules -------------------------------------------------------------

def test_fixture_contains_the_rows_that_must_be_skipped():
    prices = FIXTURE["prices"]

    assert len(prices) == 18
    assert sum(p.get("productType") != "PRODUCT_TYPE_COMPUTE" for p in prices) == 11
    assert sum(p.get("productType") == "PRODUCT_TYPE_COMPUTE" and "name" not in p for p in prices) == 1
    assert sum(p.get("name", "").endswith("_metered") and p["productType"] == "PRODUCT_TYPE_COMPUTE"
               for p in prices) == 3


def test_non_compute_products_are_neither_instances_nor_unknown():
    payload = fetch(FIXTURE)

    reported = {i["id"] for i in payload["instances"]} | set(payload["unknown_plan_codes"])
    for name in ("volume", "snapshot", "ip", "s3", "controlplane", "controlplane_metered"):
        assert name not in reported


def test_non_compute_products_are_skipped_before_their_unit_is_looked_at():
    # s3 is billed per "TiB Monat": a foreign unit outside compute must not fail the run
    response = three_types()
    response["prices"].append({
        "name": "s3", "unitAmountDecimal": 1000, "currency": "eur",
        "unitLabel": "TiB Monat", "productType": "PRODUCT_TYPE_STORAGE",
    })
    response["prices"].append({"name": "untyped", "unitAmountDecimal": 1, "currency": "usd"})

    payload = fetch(response)

    assert len(payload["instances"]) == 3
    assert payload["unknown_plan_codes"] == []


@pytest.mark.parametrize("nameless", [
    {"unitAmountDecimal": 9.99, "currency": "eur", "unitLabel": "minute", "productType": "PRODUCT_TYPE_COMPUTE"},
    {"name": "", "unitAmountDecimal": 9.99, "currency": "eur", "unitLabel": "minute",
     "productType": "PRODUCT_TYPE_COMPUTE"},
])
def test_compute_price_without_a_name_is_not_used(nameless):
    response = three_types()
    response["prices"].insert(0, nameless)

    payload = fetch(response)

    assert [i["price_hourly"] for i in payload["instances"]] == [0.75, 1.15, 1.75]
    assert payload["unknown_plan_codes"] == []


def test_metered_duplicate_collapses_into_one_instance():
    instances, unknown = metalstack.parse_prices(
        [compute("n1-medium-x86", 1.25), compute("n1-medium-x86_metered", 1.25)], SPECS,
    )

    assert [i["id"] for i in instances] == ["n1-medium-x86"]
    assert unknown == []


def test_metered_name_alone_is_the_same_machine_type():
    instances, unknown = metalstack.parse_prices([compute("c1-large-x86_metered", 2.916666667)], SPECS)

    assert [(i["id"], i["price_hourly"]) for i in instances] == [("c1-large-x86", 1.75)]
    assert unknown == []


def test_conflicting_duplicate_prices_raise():
    response = three_types()
    response["prices"].append(compute("n1-medium-x86_metered", 1.5))

    with pytest.raises(common.FetchError, match="conflicting prices for 'n1-medium-x86'"):
        fetch(response)


# --- unknown machine types --------------------------------------------------

def test_unknown_machine_type_is_reported_not_published():
    response = three_types()
    response["prices"] += [compute("g1-large-x86", 20.0), compute("g1-large-x86_metered", 20.0)]

    payload = fetch(response)

    assert payload["unknown_plan_codes"] == ["g1-large-x86"]
    assert "g1-large-x86" not in {i["id"] for i in payload["instances"]}
    assert len(payload["instances"]) == 3


def test_unknown_machine_type_is_reported_even_with_a_foreign_unit():
    # its price is never interpreted, so its unit cannot produce a wrong number
    response = three_types()
    response["prices"].append(compute("g1-large-x86", 12.0, unitLabel="hour", currency="usd"))

    assert fetch(response)["unknown_plan_codes"] == ["g1-large-x86"]


# --- failures ---------------------------------------------------------------

@pytest.mark.parametrize("response", [None, [], "prices", {}, {"prices": None}, {"prices": {"a": 1}}])
def test_response_without_a_prices_list_raises(response):
    with pytest.raises(common.FetchError, match="no 'prices' list"):
        fetch(response)


def test_empty_prices_list_raises():
    with pytest.raises(common.FetchError, match="empty 'prices' list"):
        fetch({"prices": []})


def test_price_entry_that_is_not_an_object_raises():
    response = three_types()
    response["prices"].append("n1-medium-x86")

    with pytest.raises(common.FetchError, match="not an object"):
        fetch(response)


def test_non_string_name_raises():
    response = three_types()
    response["prices"][0]["name"] = 7

    with pytest.raises(common.FetchError, match="non-string name"):
        fetch(response)


@pytest.mark.parametrize("unit", ["hour", "second", "Minute", "", None])
def test_unexpected_unit_label_raises(unit):
    with pytest.raises(common.FetchError, match="'n1-medium-x86' has unitLabel .* expected 'minute'"):
        fetch(three_types(unitLabel=unit))


@pytest.mark.parametrize("currency", ["usd", "EUR", "", None])
def test_unexpected_currency_raises(currency):
    with pytest.raises(common.FetchError, match="'n1-medium-x86' has currency .* expected 'eur'"):
        fetch(three_types(currency=currency))


@pytest.mark.parametrize("amount", ["1.25", None, True, [1.25], float("nan"), float("inf")])
def test_unparseable_amount_raises(amount):
    response = three_types()
    if amount is None:
        del response["prices"][0]["unitAmountDecimal"]
    else:
        response["prices"][0]["unitAmountDecimal"] = amount

    with pytest.raises(common.FetchError, match="unparseable unitAmountDecimal"):
        fetch(response)


@pytest.mark.parametrize("amount", [0, -1.25, 0.00001])
def test_zero_or_negative_price_raises(amount):
    with pytest.raises(common.FetchError, match="'n1-medium-x86' is not positive"):
        fetch(three_types(unitAmountDecimal=amount))


def test_fewer_than_two_known_machine_types_raises():
    response = {"prices": [compute("n1-medium-x86", 1.25), compute("z9-huge-x86", 5.0)]}

    with pytest.raises(common.FetchError, match="only 1 known machine types"):
        fetch(response)


def test_response_without_any_compute_price_raises():
    response = {"prices": [p for p in FIXTURE["prices"] if p.get("productType") != "PRODUCT_TYPE_COMPUTE"]}

    with pytest.raises(common.FetchError, match="only 0 known machine types"):
        fetch(response)


def test_two_of_three_machine_types_still_produce_a_payload():
    # the count drop is left to the plausibility gate, which blocks the PR
    response = {"prices": [compute("c1-medium-x86", 1.916666667), compute("c1-large-x86", 2.916666667)]}

    assert [i["id"] for i in fetch(response)["instances"]] == ["c1-medium-x86", "c1-large-x86"]


def test_upstream_error_propagates():
    def post(url, body, headers=None):
        raise common.FetchError(f"POST {url} failed: HTTP Error 503")

    ctx = common.Context(prices_dir=ROOT / "prices", http_post_json=post)

    with pytest.raises(common.FetchError, match="HTTP Error 503"):
        metalstack.fetch(ctx)
