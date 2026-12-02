import copy
import json
import urllib.parse
from pathlib import Path

import jsonschema
import pytest

from scripts.fetchers import cleura, common

ROOT = Path(__file__).parent.parent
SCHEMA = json.loads((ROOT / "prices" / "schema.json").read_text())
FIXTURE = json.loads((Path(__file__).parent / "fixtures" / "cleura_pricing_list.json").read_text())
FLAVORS = cleura.load_flavors()

HAND_MAINTAINED_KEYS = {
    "vat_included", "control_plane_cost", "block_storage", "object_storage",
    "load_balancer", "primary_ip", "egress", "notes", "unknown_plan_codes", "gpu_instances",
}

# Fixture rates (Kna1): generic CPU core 0.01009 EUR/h, RAM 0.00841 EUR/GB/h.
EXPECTED = [
    {
        "id": "public-1-1", "name": "Public 1vCPU 1GB", "vcpu": 1, "ram_gb": 1,
        "disk_gb": 0, "disk_type": "network",
        # 0.01009 + 0.00841 = 0.0185; x 730 = 13.505
        "price_hourly": 0.0185, "price_monthly": 13.51,
        "currency": "EUR", "architecture": "x86", "location": "eu", "category": "standard",
    },
    {
        "id": "public-4-8", "name": "Public 4vCPU 8GB", "vcpu": 4, "ram_gb": 8,
        "disk_gb": 0, "disk_type": "network",
        # 4 x 0.01009 + 8 x 0.00841 = 0.10764; x 730 = 78.5772
        "price_hourly": 0.1076, "price_monthly": 78.58,
        "currency": "EUR", "architecture": "x86", "location": "eu", "category": "standard",
    },
    {
        "id": "public-8-16", "name": "Public 8vCPU 16GB", "vcpu": 8, "ram_gb": 16,
        "disk_gb": 0, "disk_type": "network",
        # 8 x 0.01009 + 16 x 0.00841 = 0.21528; x 730 = 157.1544
        "price_hourly": 0.2153, "price_monthly": 157.15,
        "currency": "EUR", "architecture": "x86", "location": "eu", "category": "standard",
    },
]


def fixture() -> dict:
    return copy.deepcopy(FIXTURE)


def zone(data: dict, region: str) -> dict:
    return next(z for z in data["zones"] if z["region"] == region)


def set_rate(data: dict, key: str, value) -> None:
    """Set one rate in every zone, the way a real price change arrives."""
    for z in data["zones"]:
        z["prices"][key]["per_hour"] = value


def fake_ctx(response, calls: list | None = None) -> common.Context:
    def http_get_json(url, headers=None, **kwargs):
        if calls is not None:
            calls.append(url)
        return response

    def no_other_transport(*args, **kwargs):
        raise AssertionError("cleura must only use http_get_json")

    return common.Context(
        prices_dir=ROOT / "prices",
        http_get_json=http_get_json,
        http_get_text=no_other_transport,
        http_post_json=no_other_transport,
    )


# --- happy path ------------------------------------------------------------


def test_fetch_prices_every_tracked_shape_from_the_fixture():
    payload = cleura.fetch(fake_ctx(fixture()))

    assert payload["instances"] == EXPECTED
    # field order is part of the file format: the first automated PR must not reorder keys
    assert [list(i) for i in payload["instances"]] == [list(e) for e in EXPECTED]


def test_fetch_makes_one_request_to_the_allowed_host():
    calls: list[str] = []

    cleura.fetch(fake_ctx(fixture(), calls))

    assert calls == ["https://cleura.com/wp-json/custom-api/v1/pricing-list/EUR"]
    assert urllib.parse.urlparse(calls[0]).hostname in common.ALLOWED_HOSTS


def test_payload_metadata():
    payload = cleura.fetch(fake_ctx(fixture()))

    assert payload["provider"] == "cleura"
    assert payload["manual"] is False
    assert payload["source_url"] == cleura.PRICING_URL
    assert payload["fetched_at"].endswith("Z")


def test_payload_validates_against_schema():
    payload = cleura.fetch(fake_ctx(fixture()))

    jsonschema.validate(payload, SCHEMA)
    instance_schema = {**SCHEMA["$defs"]["instance"], "$defs": SCHEMA["$defs"]}
    for inst in payload["instances"]:
        jsonschema.validate(inst, instance_schema)
        assert set(SCHEMA["$defs"]["instance"]["required"]) <= set(inst)


def test_payload_owns_no_hand_maintained_key():
    payload = cleura.fetch(fake_ctx(fixture()))

    assert set(payload) == {"provider", "fetched_at", "source", "source_url", "manual", "instances"}
    assert not set(payload) & HAND_MAINTAINED_KEYS
    assert set(payload) <= common.FETCHER_OWNED_KEYS


def test_merge_keeps_the_hand_maintained_blocks():
    existing = {
        "provider": "cleura", "manual": True, "control_plane_cost": 0,
        "load_balancer": {"price_monthly": 34.44}, "notes": "kept by hand",
        "instances": [{"id": "stale"}],
    }

    merged = common.merge_price_file(existing, cleura.fetch(fake_ctx(fixture())))

    assert merged["load_balancer"] == {"price_monthly": 34.44}
    assert merged["control_plane_cost"] == 0
    assert merged["notes"] == "kept by hand"
    assert merged["manual"] is False
    assert [i["id"] for i in merged["instances"]] == ["public-1-1", "public-4-8", "public-8-16"]


# --- price arithmetic --------------------------------------------------------


def test_monthly_is_730_hours_of_the_hourly_price():
    for inst in cleura.fetch(fake_ctx(fixture()))["instances"]:
        # price_hourly is rounded to 4 places, so allow that rounding times 730, plus a cent
        tolerance = 0.00005 * common.HOURS_PER_MONTH + 0.005
        assert inst["price_monthly"] == pytest.approx(inst["price_hourly"] * 730, abs=tolerance)


def test_upstream_720_hour_estimate_is_not_used():
    prices = zone(FIXTURE, cleura.PRICE_REGION)["prices"]
    upstream_estimate = prices["generic_purpose_cpu_core"]["est_per_month"] + prices["ram"]["est_per_month"]
    # the API's own monthly column: 7.26 + 6.06 = 13.32 = 0.0185 x 720
    assert upstream_estimate == pytest.approx(13.32)

    data = fixture()
    for z in data["zones"]:
        for entry in z["prices"].values():
            entry["est_per_month"] = 99999

    assert cleura.fetch(fake_ctx(data))["instances"] == EXPECTED


def test_rate_change_reprices_every_shape():
    data = fixture()
    set_rate(data, "generic_purpose_cpu_core", 0.02)
    set_rate(data, "ram", 0.01)

    by_id = {i["id"]: i for i in cleura.fetch(fake_ctx(data))["instances"]}

    assert by_id["public-1-1"]["price_hourly"] == 0.03
    assert by_id["public-1-1"]["price_monthly"] == 21.9
    # 4 x 0.02 + 8 x 0.01 = 0.16; x 730 = 116.8
    assert by_id["public-4-8"]["price_hourly"] == 0.16
    assert by_id["public-4-8"]["price_monthly"] == 116.8
    assert by_id["public-8-16"]["price_hourly"] == 0.32
    assert by_id["public-8-16"]["price_monthly"] == 233.6


def test_string_rates_are_read_like_numbers():
    # the live API already sends strings for some rows (ms_win_server_std: "0.0655")
    assert isinstance(zone(FIXTURE, "Kna1")["prices"]["ms_win_server_std"]["per_hour"], str)

    data = fixture()
    set_rate(data, "generic_purpose_cpu_core", "0.01009")
    set_rate(data, "ram", " 0.00841 ")

    assert cleura.fetch(fake_ctx(data))["instances"] == EXPECTED


def test_monthly_is_computed_from_the_unrounded_hourly_sum():
    # 4 x 0.01009 + 8 x 0.00841 = 0.10764 -> 78.5772, not 0.1076 x 730 = 78.548
    by_id = {i["id"]: i for i in cleura.fetch(fake_ctx(fixture()))["instances"]}

    assert by_id["public-4-8"]["price_monthly"] == 78.58


def test_half_cent_rounds_up_deterministically():
    # 0.0185 x 730 is exactly 13.505; as binary floats it would round either way
    assert cleura._rounded(cleura.parse_rate(0.0185, "x") * 730, "0.01") == 13.51


# --- specs come from the map -------------------------------------------------


def test_specs_and_rate_keys_come_from_the_map():
    assert list(FLAVORS) == ["public-1-1", "public-4-8", "public-8-16"]
    for inst in cleura.fetch(fake_ctx(fixture()))["instances"]:
        spec = FLAVORS[inst["id"]]
        for field in cleura.SPEC_FIELDS:
            assert inst[field] == spec[field]
        # every tracked shape is a general-purpose one, billed at the generic core rate
        assert spec["cpu_rate"] == "generic_purpose_cpu_core"
        assert spec["ram_rate"] == "ram"


def test_shape_on_the_high_intensity_rate_uses_that_rate():
    flavors = copy.deepcopy(FLAVORS)
    flavors["public-1-1"]["cpu_rate"] = "high_intense_cpu_core"

    by_id = {i["id"]: i for i in cleura.parse_pricing(fixture(), flavors)}

    # 0.02017 + 0.00841 = 0.02858; x 730 = 20.8634
    assert by_id["public-1-1"]["price_hourly"] == 0.0286
    assert by_id["public-1-1"]["price_monthly"] == 20.86
    assert by_id["public-4-8"]["price_hourly"] == 0.1076


# --- skip rules ----------------------------------------------------------------


def test_untracked_price_rows_are_ignored():
    tracked = {"generic_purpose_cpu_core", "ram"}
    present = set(zone(FIXTURE, "Kna1")["prices"])
    # rows the endpoint really has and the fetcher must not turn into output
    assert {"loadbalancer", "ipv4", "data_transfer", "storage", "object_storage",
            "high_intense_cpu_core", "vgpu", "gardener_shoot_license", "ms_sql_ent"} <= present

    changed = fixture()
    for z in changed["zones"]:
        for key, entry in z["prices"].items():
            if key not in tracked:
                entry["per_hour"] = "not a price"

    removed = fixture()
    for z in removed["zones"]:
        z["prices"] = {k: v for k, v in z["prices"].items() if k in tracked}

    assert cleura.fetch(fake_ctx(changed))["instances"] == EXPECTED
    assert cleura.fetch(fake_ctx(removed))["instances"] == EXPECTED


def test_untracked_rows_may_differ_between_zones():
    # Kna1 lists Microsoft licence rows the other zones do not have
    assert "ms_sql_std" in zone(FIXTURE, "Kna1")["prices"]
    assert "ms_sql_std" not in zone(FIXTURE, "Fra1")["prices"]

    data = fixture()
    zone(data, "Fra1")["prices"]["loadbalancer"]["per_hour"] = 9.99

    assert cleura.fetch(fake_ctx(data))["instances"] == EXPECTED


# --- zone selection ------------------------------------------------------------


def test_fixture_has_the_three_zones_at_one_price():
    assert [z["region"] for z in FIXTURE["zones"]] == ["Kna1", "Sto2", "Fra1"]
    tables = cleura.zone_tables(FIXTURE)
    for key in ("generic_purpose_cpu_core", "ram"):
        assert len({tables[region][key]["per_hour"] for region in tables}) == 1


def test_zone_is_selected_by_region_code_not_position():
    data = fixture()
    data["zones"].reverse()
    assert data["zones"][0]["region"] != cleura.PRICE_REGION

    assert cleura.fetch(fake_ctx(data))["instances"] == EXPECTED


def test_read_rates_takes_the_named_zone():
    data = fixture()
    data["zones"] = [z for z in data["zones"] if z["region"] == "Fra1"]
    data["zones"][0]["prices"]["ram"]["per_hour"] = 0.5

    rates = cleura.read_rates(data, {"ram"}, region="Fra1")

    assert str(rates["ram"]) == "0.5"


def test_missing_price_zone_raises_instead_of_falling_back_to_another():
    data = fixture()
    data["zones"] = [z for z in data["zones"] if z["region"] != cleura.PRICE_REGION]
    assert len(data["zones"]) == 2

    with pytest.raises(common.FetchError, match=r"no zone 'Kna1' \(zones: \['Fra1', 'Sto2'\]\)"):
        cleura.fetch(fake_ctx(data))


@pytest.mark.parametrize("region", ["Sto2", "Fra1"])
def test_zones_drifting_apart_raise(region):
    data = fixture()
    zone(data, region)["prices"]["ram"]["per_hour"] = 0.00899

    with pytest.raises(common.FetchError, match=f"no longer share one price: ram is 0.00841/h in Kna1 but 0.00899/h in {region}"):
        cleura.fetch(fake_ctx(data))


def test_zone_without_a_tracked_rate_raises():
    data = fixture()
    del zone(data, "Sto2")["prices"]["generic_purpose_cpu_core"]

    with pytest.raises(common.FetchError, match="zone Sto2 has no per_hour price for 'generic_purpose_cpu_core'"):
        cleura.fetch(fake_ctx(data))


# --- upstream structure errors ---------------------------------------------------


@pytest.mark.parametrize("response", [None, [], "maintenance", 503])
def test_non_object_response_raises(response):
    with pytest.raises(common.FetchError, match="not a JSON object"):
        cleura.fetch(fake_ctx(response))


@pytest.mark.parametrize("currency, shown", [
    ({"id": "1", "code": "SEK", "name": "Svenska kronor"}, "'SEK'"),
    ({"id": "2", "code": "USD", "name": "US Dollar"}, "'USD'"),
    ({"id": "3", "code": "eur"}, "'eur'"),
    ({"id": "3"}, "None"),
    ("EUR", "None"),
    (None, "None"),
])
def test_wrong_or_missing_currency_raises(currency, shown):
    data = fixture()
    data["currency"] = currency

    with pytest.raises(common.FetchError, match=f"currency is {shown}, expected 'EUR'"):
        cleura.fetch(fake_ctx(data))


def test_absent_currency_key_raises():
    data = fixture()
    del data["currency"]

    with pytest.raises(common.FetchError, match="currency is None"):
        cleura.fetch(fake_ctx(data))


@pytest.mark.parametrize("zones", [None, [], {}, "Kna1"])
def test_missing_or_empty_zones_raise(zones):
    data = fixture()
    data["zones"] = zones

    with pytest.raises(common.FetchError, match="has no zones"):
        cleura.fetch(fake_ctx(data))


def test_absent_zones_key_raises():
    data = fixture()
    del data["zones"]

    with pytest.raises(common.FetchError, match="has no zones"):
        cleura.fetch(fake_ctx(data))


@pytest.mark.parametrize("broken", ["drop", "empty", "number", "not-an-object"])
def test_zone_without_region_code_raises(broken):
    data = fixture()
    if broken == "drop":
        del data["zones"][1]["region"]
    elif broken == "empty":
        data["zones"][1]["region"] = ""
    elif broken == "number":
        data["zones"][1]["region"] = 2
    else:
        data["zones"][1] = "Sto2"

    with pytest.raises(common.FetchError, match="zone without a region code"):
        cleura.fetch(fake_ctx(data))


def test_duplicate_region_code_raises():
    data = fixture()
    data["zones"][2]["region"] = "Kna1"

    with pytest.raises(common.FetchError, match="zone 'Kna1' twice"):
        cleura.fetch(fake_ctx(data))


@pytest.mark.parametrize("prices", [None, [], "n/a"])
def test_zone_without_prices_table_raises(prices):
    data = fixture()
    zone(data, "Kna1")["prices"] = prices

    with pytest.raises(common.FetchError, match="zone Kna1 has no prices table"):
        cleura.fetch(fake_ctx(data))


@pytest.mark.parametrize("key", ["generic_purpose_cpu_core", "ram"])
def test_missing_rate_row_raises(key):
    data = fixture()
    for z in data["zones"]:
        del z["prices"][key]

    with pytest.raises(common.FetchError, match=f"zone Kna1 has no per_hour price for '{key}'"):
        cleura.fetch(fake_ctx(data))


@pytest.mark.parametrize("entry", [{"est_per_month": 7.26}, 0.01009, None, []])
def test_rate_row_without_per_hour_raises(entry):
    data = fixture()
    for z in data["zones"]:
        z["prices"]["ram"] = entry

    with pytest.raises(common.FetchError, match="zone Kna1 has no per_hour price for 'ram'"):
        cleura.fetch(fake_ctx(data))


@pytest.mark.parametrize("value", ["n/a", "", "0,01009", "€0.01", None, True, [0.01], {"value": 0.01}])
def test_unparseable_rate_raises(value):
    data = fixture()
    set_rate(data, "generic_purpose_cpu_core", value)

    with pytest.raises(common.FetchError, match=r"Kna1 generic_purpose_cpu_core\.per_hour is not a number"):
        cleura.fetch(fake_ctx(data))


@pytest.mark.parametrize("value", [0, 0.0, "0", -0.01, "-0.01", float("nan"), float("inf"), "NaN", "Infinity"])
def test_zero_negative_or_non_finite_rate_raises(value):
    data = fixture()
    set_rate(data, "ram", value)

    with pytest.raises(common.FetchError, match=r"Kna1 ram\.per_hour is not a positive price"):
        cleura.fetch(fake_ctx(data))


# --- map errors and the floor ------------------------------------------------------


def test_floor_rejects_a_shrunken_map(monkeypatch):
    shrunk = {k: v for k, v in FLAVORS.items() if k != "public-8-16"}
    monkeypatch.setattr(cleura, "load_flavors", lambda: shrunk)

    with pytest.raises(common.FetchError, match="only 2 Cleura instances priced.*at least 3"):
        cleura.fetch(fake_ctx(fixture()))


def test_floor_rejects_an_empty_map():
    with pytest.raises(common.FetchError, match="only 0 Cleura instances priced"):
        cleura.parse_pricing(fixture(), {})


def test_floor_matches_the_shipped_map():
    assert len(FLAVORS) >= cleura.MIN_INSTANCES == 3


@pytest.mark.parametrize("flavors", [None, [], "public-1-1"])
def test_map_that_is_not_an_object_raises(flavors):
    with pytest.raises(common.FetchError, match="cleura_flavors.json is not a JSON object"):
        cleura.parse_pricing(fixture(), flavors)


@pytest.mark.parametrize("field", list(cleura.SPEC_FIELDS + cleura.RATE_FIELDS))
def test_map_entry_missing_a_field_raises(field):
    flavors = copy.deepcopy(FLAVORS)
    del flavors["public-4-8"][field]

    with pytest.raises(common.FetchError, match=f"entry 'public-4-8' lacks {field}"):
        cleura.parse_pricing(fixture(), flavors)


@pytest.mark.parametrize("field", ["vcpu", "ram_gb"])
@pytest.mark.parametrize("value", [0, -1, "4", None, True])
def test_map_entry_with_invalid_size_raises(field, value):
    flavors = copy.deepcopy(FLAVORS)
    flavors["public-4-8"][field] = value

    with pytest.raises(common.FetchError, match=f"entry 'public-4-8' has an invalid {field}"):
        cleura.parse_pricing(fixture(), flavors)


def test_map_entry_naming_an_unknown_rate_raises():
    flavors = copy.deepcopy(FLAVORS)
    flavors["public-4-8"]["cpu_rate"] = "burstable_cpu_core"

    with pytest.raises(common.FetchError, match="zone Kna1 has no per_hour price for 'burstable_cpu_core'"):
        cleura.parse_pricing(fixture(), flavors)


def test_map_values_are_valid_schema_enums():
    props = SCHEMA["$defs"]["instance"]["properties"]
    for spec in FLAVORS.values():
        assert spec["disk_type"] in props["disk_type"]["enum"]
        assert spec["architecture"] in props["architecture"]["enum"]
        assert spec["category"] in props["category"]["enum"]
