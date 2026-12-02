import copy
import json
from pathlib import Path

import jsonschema
import pytest

from scripts.fetchers import common, nws

ROOT = Path(__file__).parent.parent
SCHEMA = json.loads((ROOT / "prices" / "schema.json").read_text())
# Recorded response of https://my.nws.netways.de/prices/vms, byte for byte.
FIXTURE = json.loads((Path(__file__).parent / "fixtures" / "nws_vms.json").read_text())

HAND_MAINTAINED_KEYS = {
    "load_balancer", "block_storage", "object_storage", "egress", "control_plane_cost",
    "notes", "vat_included", "primary_ip", "snapshots", "component_pricing",
}


def _ctx(response):
    calls = []

    def http_get_json(url, headers=None):
        calls.append(url)
        if isinstance(response, Exception):
            raise response
        return copy.deepcopy(response)

    ctx = common.Context(prices_dir=ROOT / "prices", http_get_json=http_get_json)
    ctx.calls = calls
    return ctx


def _fetch(rows=FIXTURE):
    return nws.fetch(_ctx(rows))


def _rows(**changes):
    """The fixture with the s1.small row altered; a value of ``...`` drops the key."""
    rows = copy.deepcopy(FIXTURE)
    row = next(r for r in rows if r["name"] == "s1.small")
    for key, value in changes.items():
        if value is ...:
            del row[key]
        else:
            row[key] = value
    return rows


def _by_id(payload, key="instances"):
    return {inst["id"]: inst for inst in payload[key]}


# --- happy path ---------------------------------------------------------------

def test_fetch_reads_the_recorded_price_list():
    ctx = _ctx(FIXTURE)
    payload = nws.fetch(ctx)

    assert ctx.calls == ["https://my.nws.netways.de/prices/vms"]
    assert payload["provider"] == "nws"
    assert payload["manual"] is False
    assert payload["source"] == "https://my.nws.netways.de/prices/vms"
    assert payload["source_url"] == "https://nws.netways.de/en/prices"
    assert payload["unknown_plan_codes"] == []
    # every upstream row lands in exactly one of the two lists
    assert len(FIXTURE) == 30
    assert len(payload["instances"]) == 23
    assert len(payload["gpu_instances"]) == 7


def test_ids_keep_the_order_of_the_price_file():
    payload = _fetch()

    assert [i["id"] for i in payload["instances"]] == [
        "s1.small", "s1.medium", "s1.large", "s1.xlarge", "s1.xxlarge", "s1.xxxlarge",
        "s2.small", "s2.medium", "s2.large", "s2.xlarge", "s2.xxlarge", "s2.xxxlarge",
        "p1.small", "p1.medium", "p1.large", "p1.xlarge", "p1.xxlarge", "p1.xxxlarge",
        "d1.small", "d1.medium", "d1.large", "d1.xlarge", "d1.xxlarge",
    ]
    assert [i["id"] for i in payload["gpu_instances"]] == [
        "g1.large", "g1.xlarge", "g1.xxlarge", "g2.large", "g2.xlarge", "g2.xxlarge", "g3.xxlarge",
    ]


def test_instance_carries_the_exact_field_set_of_the_price_file():
    inst = _by_id(_fetch())["s1.small"]

    # 0.01997 EUR/h x 730 = 14.5781
    assert inst == {
        "id": "s1.small",
        "name": "General Purpose Small",
        "vcpu": 2,
        "ram_gb": 2,
        "disk_gb": 25,
        "disk_type": "nvme",
        "price_hourly": 0.01997,
        "price_monthly": 14.58,
        "currency": "EUR",
        "architecture": "x86",
        "category": "compute",
        "range": "General Purpose",
        "cpu_type": "AMD EPYC™ 9355 (3.55 GHz)",
        "location": "nbg4",
    }
    assert list(inst) == [
        "id", "name", "vcpu", "ram_gb", "disk_gb", "disk_type", "price_hourly", "price_monthly",
        "currency", "architecture", "category", "range", "cpu_type", "location",
    ]


@pytest.mark.parametrize("flavor, name, vcpu, ram_gb, disk_gb, hourly, monthly, category, range_", [
    ("s1.xxxlarge", "General Purpose xxxLarge", 16, 64, 200, 0.3364, 245.57, "compute", "General Purpose"),
    ("s2.medium", "General Purpose Storage+ Medium", 4, 4, 100, 0.05234, 38.21, "compute",
     "General Purpose Storage+"),
    ("p1.xxxlarge", "Performance Optimized xxxLarge", 64, 128, 800, 0.99296, 724.86, "compute",
     "Performance Optimized"),
    ("d1.small", "Dedicated Small", 2, 8, 125, 0.10258, 74.88, "dedicated", "Dedicated"),
    ("d1.xxlarge", "Dedicated xxLarge", 32, 128, 2000, 1.64128, 1198.13, "dedicated", "Dedicated"),
])
def test_instance_specs_and_prices(flavor, name, vcpu, ram_gb, disk_gb, hourly, monthly, category, range_):
    inst = _by_id(_fetch())[flavor]

    assert inst["name"] == name
    assert (inst["vcpu"], inst["ram_gb"], inst["disk_gb"]) == (vcpu, ram_gb, disk_gb)
    assert inst["price_hourly"] == hourly
    assert inst["price_monthly"] == monthly
    assert inst["category"] == category
    assert inst["range"] == range_
    assert inst["disk_type"] == "nvme"
    assert inst["architecture"] == "x86"
    assert inst["currency"] == "EUR"


def test_gpu_instance_carries_the_exact_field_set_of_the_price_file():
    gpus = _by_id(_fetch(), "gpu_instances")

    # 0.9482 EUR/h x 730 = 692.186; the file's gpu_instances carry no hourly price
    assert gpus["g1.large"] == {
        "id": "g1.large",
        "name": "GPU Accelerated Large",
        "vcpu": 4,
        "ram_gb": 16,
        "disk_gb": 200,
        "gpu_count": 1,
        "gpu": "NVIDIA A10",
        "price_monthly": 692.19,
        "currency": "EUR",
    }
    assert list(gpus["g1.large"]) == [
        "id", "name", "vcpu", "ram_gb", "disk_gb", "gpu_count", "gpu", "price_monthly", "currency",
    ]


@pytest.mark.parametrize("flavor, name, vcpu, ram_gb, disk_gb, gpu, monthly", [
    ("g1.xxlarge", "GPU Accelerated xxLarge", 16, 64, 500, "NVIDIA A10", 894.32),
    ("g2.large", "GPU Accelerated Large", 4, 16, 200, "NVIDIA A40", 860.09),
    ("g2.xlarge", "GPU Accelerated xLarge", 8, 32, 350, "NVIDIA A40", 933.45),
    # 2.380227 EUR/h x 730 = 1737.56571
    ("g3.xxlarge", "GPU Accelerated xxLarge", 32, 32, 400, "NVIDIA Blackwell RTX 6000", 1737.57),
])
def test_gpu_instance_specs_and_prices(flavor, name, vcpu, ram_gb, disk_gb, gpu, monthly):
    inst = _by_id(_fetch(), "gpu_instances")[flavor]

    assert inst["name"] == name
    assert (inst["vcpu"], inst["ram_gb"], inst["disk_gb"]) == (vcpu, ram_gb, disk_gb)
    assert inst["gpu"] == gpu
    assert inst["gpu_count"] == 1
    assert inst["price_monthly"] == monthly
    assert inst["currency"] == "EUR"


def test_gpu_flavors_are_not_duplicated_into_instances():
    payload = _fetch()

    assert not set(_by_id(payload)) & set(_by_id(payload, "gpu_instances"))
    assert not any(i["id"].startswith("g") for i in payload["instances"])


# --- schema and payload shape -------------------------------------------------

def test_payload_validates_against_the_price_schema():
    payload = _fetch()

    jsonschema.validate(payload, SCHEMA, format_checker=jsonschema.FormatChecker())

    instance = SCHEMA["$defs"]["instance"]["properties"]
    for inst in payload["instances"]:
        assert inst["category"] in instance["category"]["enum"]
        assert inst["disk_type"] in instance["disk_type"]["enum"]
        assert inst["architecture"] in instance["architecture"]["enum"]
        assert inst["currency"] in instance["currency"]["enum"]
        assert isinstance(inst["vcpu"], int) and isinstance(inst["ram_gb"], int)


def test_payload_contains_only_fetcher_owned_keys():
    payload = _fetch()

    assert set(payload) == {
        "provider", "fetched_at", "source", "source_url", "manual",
        "instances", "gpu_instances", "unknown_plan_codes",
    }
    assert set(payload) <= common.FETCHER_OWNED_KEYS
    assert not set(payload) & HAND_MAINTAINED_KEYS


def test_merge_keeps_the_hand_maintained_blocks():
    existing = {
        "provider": "nws", "manual": True, "vat_included": False, "control_plane_cost": 50.4,
        "load_balancer": {"price_monthly": 23.0}, "instances": [], "gpu_instances": [],
    }

    merged = common.merge_price_file(existing, _fetch())

    assert merged["manual"] is False
    assert merged["vat_included"] is False
    assert merged["control_plane_cost"] == 50.4
    assert merged["load_balancer"] == {"price_monthly": 23.0}
    assert len(merged["instances"]) == 23 and len(merged["gpu_instances"]) == 7


def test_the_only_host_contacted_is_allowlisted():
    assert nws.VMS_URL.startswith("https://my.nws.netways.de/")
    assert "my.nws.netways.de" in common.ALLOWED_HOSTS


# --- 730-hour month -----------------------------------------------------------

def test_monthly_price_is_the_hourly_rate_times_730():
    payload = _fetch()
    upstream = {row["name"]: row for row in FIXTURE}

    assert common.HOURS_PER_MONTH == 730
    for inst in payload["instances"]:
        assert inst["price_hourly"] == upstream[inst["id"]]["hour"]
        assert inst["price_monthly"] == round(inst["price_hourly"] * 730, 2)
    for inst in payload["gpu_instances"]:
        assert inst["price_monthly"] == round(upstream[inst["id"]]["hour"] * 730, 2)


def test_upstream_720_hour_month_is_never_published():
    payload = _fetch()
    upstream = {row["name"]: row for row in FIXTURE}

    for inst in payload["instances"] + payload["gpu_instances"]:
        row = upstream[inst["id"]]
        assert row["month"] == pytest.approx(row["hour"] * 720, abs=0.006)
        assert inst["price_monthly"] > row["month"]
        assert inst["price_monthly"] / row["month"] == pytest.approx(730 / 720, rel=1e-3)


def test_price_given_as_a_numeric_string_is_read():
    # the sibling /prices/resources endpoint already sends "hour" as a string
    inst = _by_id(_fetch(_rows(hour="0.01997")))["s1.small"]

    assert inst["price_hourly"] == 0.01997
    assert inst["price_monthly"] == 14.58


def test_ram_is_megabytes():
    assert _by_id(_fetch(_rows(ram=1536)))["s1.small"]["ram_gb"] == 1.5
    assert _by_id(_fetch(_rows(ram=4096)))["s1.small"]["ram_gb"] == 4


# --- skip rules: unknown flavors are reported, never guessed -----------------

def _with(*extra):
    return copy.deepcopy(FIXTURE) + [dict(row) for row in extra]


@pytest.mark.parametrize("row", [
    # a family the tables do not know
    {"name": "m1.large", "vcpu": 8, "ram": 65536, "disk": 100, "hour": 0.2, "month": 144.0},
    # a tracked family in a size without a name label
    {"name": "s1.tiny", "vcpu": 1, "ram": 1024, "disk": 10, "hour": 0.01, "month": 7.2},
    # not a family.size name at all
    {"name": "custom", "vcpu": 1, "ram": 1024, "disk": 10, "hour": 0.01, "month": 7.2},
    {"name": "s1.small.v2", "vcpu": 2, "ram": 2048, "disk": 25, "hour": 0.02, "month": 14.4},
    # a GPU family in a size whose GPU count nobody verified
    {"name": "g3.xxxlarge", "vcpu": 64, "ram": 65536, "disk": 800, "hour": 4.7, "month": 3384.0,
     "gpu": "RTX 6000 Blackwell Server Edition"},
    # an unknown GPU family
    {"name": "g4.large", "vcpu": 4, "ram": 16384, "disk": 200, "hour": 1.5, "month": 1080.0, "gpu": "L40S"},
    # an unknown flavor is reported by name alone, even with a broken row
    {"name": "z9.small"},
])
def test_unknown_flavor_is_reported_and_not_published(row):
    payload = _fetch(_with(row))

    assert payload["unknown_plan_codes"] == [row["name"]]
    assert row["name"] not in _by_id(payload)
    assert row["name"] not in _by_id(payload, "gpu_instances")
    assert len(payload["instances"]) == 23 and len(payload["gpu_instances"]) == 7


def test_gpu_family_with_another_card_is_reported_not_mislabelled():
    rows = copy.deepcopy(FIXTURE)
    next(r for r in rows if r["name"] == "g1.large")["gpu"] = "L4"

    payload = _fetch(rows)

    assert payload["unknown_plan_codes"] == ["g1.large"]
    assert "g1.large" not in _by_id(payload, "gpu_instances")
    assert len(payload["gpu_instances"]) == 6


def test_gpu_family_row_without_a_card_is_reported():
    rows = copy.deepcopy(FIXTURE)
    del next(r for r in rows if r["name"] == "g2.xlarge")["gpu"]

    payload = _fetch(rows)

    assert payload["unknown_plan_codes"] == ["g2.xlarge"]
    assert "g2.xlarge" not in _by_id(payload, "gpu_instances")


def test_cpu_family_row_with_a_card_is_reported():
    payload = _fetch(_rows(gpu="A10"))

    assert payload["unknown_plan_codes"] == ["s1.small"]
    assert "s1.small" not in _by_id(payload)
    assert "s1.small" not in _by_id(payload, "gpu_instances")


def test_unknown_plan_codes_are_sorted():
    payload = _fetch(_with({"name": "z9.small"}, {"name": "m1.large"}, {"name": "custom"}))

    assert payload["unknown_plan_codes"] == ["custom", "m1.large", "z9.small"]


# --- failures are loud --------------------------------------------------------

@pytest.mark.parametrize("response, message", [
    ({"vms": []}, "not a JSON array but dict"),
    (None, "not a JSON array but NoneType"),
    ([], "price list is empty"),
    (["s1.small"], "row is not an object"),
    ([{"vcpu": 2, "ram": 2048, "disk": 25, "hour": 0.01997, "month": 14.38}], "has no flavor name"),
    ([{"name": "", "vcpu": 2}], "has no flavor name"),
    ([{"name": 7, "vcpu": 2}], "has no flavor name"),
])
def test_unexpected_structure_raises(response, message):
    with pytest.raises(common.FetchError, match=message):
        _fetch(response)


def test_duplicate_flavor_raises():
    with pytest.raises(common.FetchError, match="flavor 's2.small' twice"):
        _fetch(_with({"name": "s2.small", "vcpu": 2, "ram": 2048, "disk": 50, "hour": 0.02617, "month": 18.84}))


@pytest.mark.parametrize("key", ["vcpu", "ram", "disk", "hour", "month"])
def test_missing_key_raises(key):
    with pytest.raises(common.FetchError, match=f"flavor 's1.small' has no '{key}'"):
        _fetch(_rows(**{key: ...}))


def test_missing_key_on_a_gpu_flavor_raises():
    rows = copy.deepcopy(FIXTURE)
    del next(r for r in rows if r["name"] == "g3.xxlarge")["hour"]

    with pytest.raises(common.FetchError, match="flavor 'g3.xxlarge' has no 'hour'"):
        _fetch(rows)


@pytest.mark.parametrize("changes, message", [
    ({"vcpu": 2.5}, "'vcpu' is not a whole number: 2.5"),
    ({"vcpu": "2"}, "'vcpu' is not a whole number: '2'"),
    ({"vcpu": True}, "'vcpu' is not a whole number: True"),
    ({"vcpu": None}, "'vcpu' is not a whole number: None"),
    ({"vcpu": 0}, "'vcpu' is below 1: 0"),
    ({"ram": 0}, "'ram' is below 1: 0"),
    ({"ram": float("nan")}, "'ram' is not a whole number"),
    ({"disk": -25}, "'disk' is below 0: -25"),
    ({"disk": "25 GB"}, "'disk' is not a whole number"),
])
def test_unusable_spec_raises(changes, message):
    with pytest.raises(common.FetchError, match=message):
        _fetch(_rows(**changes))


@pytest.mark.parametrize("changes, message", [
    ({"hour": "n/a"}, "'hour' is not a price: 'n/a'"),
    ({"hour": None}, "'hour' is not a price: None"),
    ({"hour": True}, "'hour' is not a price: True"),
    ({"hour": [0.01997]}, "'hour' is not a price"),
    ({"hour": 0}, "'hour' is not a positive price: 0"),
    ({"hour": -0.01997}, "'hour' is not a positive price"),
    ({"hour": float("inf")}, "'hour' is not a positive price"),
    ({"month": None}, "'month' is not a price: None"),
    ({"month": 0}, "'month' is not a positive price: 0"),
])
def test_unparseable_price_raises(changes, message):
    with pytest.raises(common.FetchError, match=message):
        _fetch(_rows(**changes))


@pytest.mark.parametrize("changes", [
    {"hour": 1.997},              # rate in cents: 'month' no longer a month of 'hour'
    {"hour": 14.38},              # monthly figure in the hourly field
    {"month": 0.01997},           # hourly figure in the monthly field
    {"month": 14.38 * 12},        # yearly figure
])
def test_hour_and_month_that_disagree_raise(changes):
    with pytest.raises(common.FetchError, match="expected about 720; the price fields changed meaning"):
        _fetch(_rows(**changes))


def test_upstream_moving_to_a_730_hour_month_still_reads():
    inst = _by_id(_fetch(_rows(month=14.58)))["s1.small"]

    assert inst["price_monthly"] == 14.58


def test_too_few_instances_raises():
    rows = [r for r in FIXTURE if not r["name"].startswith(("s2.", "p1."))]

    with pytest.raises(common.FetchError, match="yielded 11 instances, expected at least 15"):
        _fetch(rows)


def test_renamed_families_fail_instead_of_shrinking_the_file():
    rows = copy.deepcopy(FIXTURE)
    for row in rows:
        row["name"] = row["name"].replace("s1.", "std1.").replace("p1.", "perf1.")

    with pytest.raises(common.FetchError, match="expected at least 15; unrecognised flavors: .*'perf1.large'"):
        _fetch(rows)


def test_too_few_gpu_instances_raises():
    rows = [r for r in FIXTURE if "gpu" not in r]

    with pytest.raises(common.FetchError, match="yielded 0 GPU instances, expected at least 4"):
        _fetch(rows)


def test_upstream_failure_propagates():
    with pytest.raises(common.FetchError, match="HTTP Error 503"):
        _fetch(common.FetchError("GET https://my.nws.netways.de/prices/vms failed: HTTP Error 503"))


# --- the hand-kept tables ------------------------------------------------------

def test_tables_use_schema_enum_values():
    instance = SCHEMA["$defs"]["instance"]["properties"]

    for attrs in nws.FAMILIES.values():
        assert attrs["category"] in instance["category"]["enum"]
    assert nws.DISK_TYPE in instance["disk_type"]["enum"]
    assert nws.ARCHITECTURE in instance["architecture"]["enum"]
    assert nws.CURRENCY in instance["currency"]["enum"]
    assert not set(nws.FAMILIES) & set(nws.GPU_FAMILIES)
    for gpu in nws.GPU_FAMILIES.values():
        assert set(gpu["gpu_count"]) <= set(nws.SIZE_LABELS)
        assert all(isinstance(n, int) and n >= 1 for n in gpu["gpu_count"].values())
