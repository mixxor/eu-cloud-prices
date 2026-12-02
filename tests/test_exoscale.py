import json
import urllib.parse
from pathlib import Path

import jsonschema
import pytest

from scripts.fetchers import common, exoscale

ROOT = Path(__file__).parent.parent
SCHEMA = json.loads((ROOT / "prices" / "schema.json").read_text())
FIXTURE = json.loads((Path(__file__).parent / "fixtures" / "exoscale_opencompute.json").read_text())
SPECS = exoscale.load_specs()

#: id -> (hourly, monthly) for every tracked instance, as recorded in the fixture.
EXPECTED_PRICES = {
    "cpu.extra-large": (0.23333, 170.33),
    "cpu.huge": (0.46666, 340.66),
    "cpu.mega": (0.93333, 681.33),
    "cpu.titan": (1.86667, 1362.67),
    "memory.extra-large": (0.14, 102.2),
    "memory.huge": (0.28, 204.4),
    "memory.mega": (0.56, 408.8),
    "memory.titan": (1.12, 817.6),
    "standard.micro": (0.00729, 5.32),
    "standard.tiny": (0.01458, 10.64),
    "standard.small": (0.02333, 17.03),
    "standard.medium": (0.04666, 34.06),
    "standard.large": (0.09333, 68.13),
    "standard.extra-large": (0.18667, 136.27),
    "standard.huge": (0.37334, 272.54),
    "standard.mega": (0.74667, 545.07),
    "standard.titan": (1.49333, 1090.13),
    "standard.jumbo": (2.24, 1635.2),
    "storage.extra-large": (0.14, 102.2),
    "storage.huge": (0.28, 204.4),
    "storage.mega": (0.56, 408.8),
    "storage.titan": (1.12, 817.6),
    "storage.jumbo": (1.86667, 1362.67),
}

HAND_MAINTAINED_KEYS = {
    "control_plane_cost", "load_balancer", "block_storage", "egress", "object_storage",
    "primary_ip", "snapshots", "notes", "vat_included", "gpu_instances",
}


def _response(**eur_overrides):
    """A deep copy of the recorded response; a value of None removes that EUR key."""
    data = json.loads(json.dumps(FIXTURE))
    for key, value in eur_overrides.items():
        if value is None:
            del data["eur"][key]
        else:
            data["eur"][key] = value
    return data


def _ctx(tmp_path, response, calls=None):
    def fake_get(url, *args, **kwargs):
        if calls is not None:
            calls.append(url)
        return response

    return common.Context(prices_dir=tmp_path, http_get_json=fake_get)


def _fetch(tmp_path, response=FIXTURE):
    return exoscale.fetch(_ctx(tmp_path, response))


# --- happy path ---

def test_fetch_reads_every_tracked_instance_with_its_recorded_price(tmp_path):
    payload = _fetch(tmp_path)

    got = {i["id"]: (i["price_hourly"], i["price_monthly"]) for i in payload["instances"]}
    assert got == EXPECTED_PRICES


def test_instances_carry_the_full_field_set_in_price_file_order(tmp_path):
    by_id = {i["id"]: i for i in _fetch(tmp_path)["instances"]}

    assert by_id["standard.micro"] == {
        "id": "standard.micro",
        "name": "Micro",
        "vcpu": 1,
        "ram_gb": 0.5,
        "disk_gb": 10,
        "disk_type": "ssd",
        "price_hourly": 0.00729,
        "price_monthly": 5.32,
        "currency": "EUR",
        "architecture": "x86",
        "location": "eu",
        "category": "standard",
    }
    assert list(by_id["standard.micro"]) == [
        "id", "name", "vcpu", "ram_gb", "disk_gb", "disk_type", "price_hourly",
        "price_monthly", "currency", "architecture", "location", "category",
    ]
    assert by_id["cpu.titan"] == {
        "id": "cpu.titan",
        "name": "CPU Titan",
        "vcpu": 40,
        "ram_gb": 128,
        "disk_gb": 10,
        "disk_type": "ssd",
        "price_hourly": 1.86667,
        "price_monthly": 1362.67,
        "currency": "EUR",
        "architecture": "x86",
        "location": "eu",
        "category": "compute",
    }
    assert by_id["storage.jumbo"] == {
        "id": "storage.jumbo",
        "name": "Storage Jumbo",
        "vcpu": 24,
        "ram_gb": 225,
        "disk_gb": 10000,
        "disk_type": "ssd",
        "price_hourly": 1.86667,
        "price_monthly": 1362.67,
        "currency": "EUR",
        "architecture": "x86",
        "location": "eu",
        "category": "storage",
    }
    memory_huge = by_id["memory.huge"]
    assert (memory_huge["vcpu"], memory_huge["ram_gb"], memory_huge["category"]) == (4, 32, "memory")


def test_instances_keep_the_order_of_the_spec_map(tmp_path):
    ids = [i["id"] for i in _fetch(tmp_path)["instances"]]

    assert ids == [spec["id"] for spec in SPECS.values()]
    assert ids == list(EXPECTED_PRICES)


def test_fetch_makes_one_request_to_the_allowed_pricing_host(tmp_path):
    calls = []
    exoscale.fetch(_ctx(tmp_path, FIXTURE, calls))

    assert calls == ["https://portal.exoscale.com/api/pricing/opencompute"]
    assert urllib.parse.urlparse(calls[0]).hostname in common.ALLOWED_HOSTS


def test_payload_validates_against_the_schema(tmp_path):
    payload = _fetch(tmp_path)

    jsonschema.validate(payload, SCHEMA)
    for inst in payload["instances"]:
        jsonschema.validate(inst, SCHEMA["$defs"]["instance"])


def test_payload_owns_only_fetcher_keys(tmp_path):
    payload = _fetch(tmp_path)

    assert set(payload) == {
        "provider", "fetched_at", "source", "source_url", "manual", "instances", "unknown_plan_codes",
    }
    assert set(payload) <= common.FETCHER_OWNED_KEYS
    assert not set(payload) & HAND_MAINTAINED_KEYS
    assert payload["provider"] == "exoscale"
    assert payload["manual"] is False
    assert payload["source_url"] == exoscale.BASE_URL


# --- prices ---

def test_monthly_is_730_hours_of_the_hourly_price(tmp_path):
    assert common.HOURS_PER_MONTH == 730
    for inst in _fetch(tmp_path)["instances"]:
        assert inst["price_monthly"] == pytest.approx(inst["price_hourly"] * 730, abs=0.005 + 1e-9), inst["id"]
        assert inst["price_monthly"] == round(inst["price_monthly"], 2)


def test_monthly_is_derived_from_the_unrounded_hourly_price(tmp_path):
    # Like the upstream GPU prices, which use all 8 decimals: 2.1145845 * 730 = 1543.646685
    payload = _fetch(tmp_path, _response(running_micro="2.11458450"))
    by_id = {i["id"]: i for i in payload["instances"]}

    assert by_id["standard.micro"]["price_hourly"] == 2.1145845
    assert by_id["standard.micro"]["price_monthly"] == 1543.65


def test_exact_half_cent_rounds_up(tmp_path):
    # 0.0005 * 730 = 0.365 exactly; a binary float would round it to 0.36
    payload = _fetch(tmp_path, _response(running_micro="0.00050000"))
    by_id = {i["id"]: i for i in payload["instances"]}

    assert by_id["standard.micro"]["price_monthly"] == 0.37


def test_only_the_eur_map_is_read(tmp_path):
    response = _response()
    for other in ("chf", "usd"):
        response[other] = {key: "999.00000000" for key in response[other]}

    payload = _fetch(tmp_path, response)

    assert {i["id"]: (i["price_hourly"], i["price_monthly"]) for i in payload["instances"]} == EXPECTED_PRICES
    assert all(i["currency"] == "EUR" for i in payload["instances"])


# --- skip rules ---

def test_other_products_in_the_price_map_are_ignored(tmp_path):
    payload = _fetch(tmp_path)
    emitted = {i["id"] for i in payload["instances"]} | set(payload["unknown_plan_codes"])

    for key in ("network_load_balancer", "volume", "volume_data", "traffic", "traffic_free",
                "eip_address", "snapshot", "template"):
        assert key in FIXTURE["eur"]
        assert key not in emitted
    assert len(payload["instances"]) == 23


def test_instance_keys_without_specs_are_reported_not_published(tmp_path):
    payload = _fetch(tmp_path)
    unknown = payload["unknown_plan_codes"]

    # GPU families are not tracked in the price file
    assert "running_gpu2_small" in unknown
    assert "running_gpurtx6000pro_huge" in unknown
    # sizes of tracked families that have no verified spec entry yet
    assert "running_colossus" in unknown
    assert "running_cpu_colossus" in unknown
    assert "running_cpu_titan48c" in unknown

    assert unknown == sorted(unknown)
    assert len(unknown) == 29
    assert not set(unknown) & set(SPECS)
    assert set(unknown) | set(SPECS) == {k for k in FIXTURE["eur"] if k.startswith("running_")}


def test_new_upstream_instance_key_is_reported(tmp_path):
    payload = _fetch(tmp_path, _response(running_memory_colossus="2.50000000"))

    assert "running_memory_colossus" in payload["unknown_plan_codes"]
    assert len(payload["instances"]) == 23


def test_unparseable_price_of_an_untracked_key_does_not_fail_the_fetch(tmp_path):
    payload = _fetch(tmp_path, _response(traffic_free="0E-8", running_gpu2_small="n/a"))

    assert len(payload["instances"]) == 23
    assert "running_gpu2_small" in payload["unknown_plan_codes"]


def test_mapped_instance_missing_upstream_is_left_out_and_the_rest_is_kept(tmp_path):
    payload = _fetch(tmp_path, _response(running_storage_jumbo=None))
    ids = [i["id"] for i in payload["instances"]]

    assert "storage.jumbo" not in ids
    assert len(ids) == 22
    assert "running_storage_jumbo" not in payload["unknown_plan_codes"]


# --- failures ---

def test_fewer_instances_than_the_floor_fails(tmp_path):
    gone = [k for k in SPECS if k.startswith(("running_storage_", "running_cpu_"))]
    assert 23 - len(gone) < exoscale.MIN_INSTANCES

    with pytest.raises(common.FetchError, match=r"only 14 of 23 .*running_cpu_extra_large"):
        _fetch(tmp_path, _response(**{key: None for key in gone}))


def test_floor_is_the_boundary(tmp_path):
    gone = list(SPECS)[: 23 - exoscale.MIN_INSTANCES]

    payload = _fetch(tmp_path, _response(**{key: None for key in gone}))
    assert len(payload["instances"]) == exoscale.MIN_INSTANCES

    one_more = gone + [list(SPECS)[len(gone)]]
    with pytest.raises(common.FetchError, match="minimum 18"):
        _fetch(tmp_path, _response(**{key: None for key in one_more}))


def test_renamed_instance_keys_fail_instead_of_emptying_the_file(tmp_path):
    response = _response()
    response["eur"] = {key.replace("running_", "instance_"): value for key, value in response["eur"].items()}

    with pytest.raises(common.FetchError, match="only 0 of 23"):
        _fetch(tmp_path, response)


def test_missing_eur_map_fails(tmp_path):
    response = _response()
    del response["eur"]

    with pytest.raises(common.FetchError, match=r"no 'eur' price map .*\['chf', 'usd'\]"):
        _fetch(tmp_path, response)


@pytest.mark.parametrize("eur", [{}, [], None, "0.1"])
def test_empty_or_malformed_eur_map_fails(tmp_path, eur):
    response = _response()
    response["eur"] = eur

    with pytest.raises(common.FetchError, match="no 'eur' price map"):
        _fetch(tmp_path, response)


@pytest.mark.parametrize("response", [[], "maintenance", None, 3])
def test_response_that_is_not_an_object_fails(tmp_path, response):
    with pytest.raises(common.FetchError, match="expected an object keyed by currency"):
        _fetch(tmp_path, response)


@pytest.mark.parametrize("raw", ["", "abc", "0,14", "0.14 EUR"])
def test_unparseable_price_fails(tmp_path, raw):
    with pytest.raises(common.FetchError, match="'running_medium' is not a number"):
        _fetch(tmp_path, _response(running_medium=raw))


@pytest.mark.parametrize("raw", [0.04666, 1, True, {"amount": "0.04666"}, ["0.04666"]])
def test_price_that_is_not_a_string_fails(tmp_path, raw):
    with pytest.raises(common.FetchError, match="'running_medium' is .* expected a decimal string"):
        _fetch(tmp_path, _response(running_medium=raw))


def test_null_price_fails(tmp_path):
    response = _response()
    response["eur"]["running_medium"] = None

    with pytest.raises(common.FetchError, match="'running_medium' is NoneType"):
        _fetch(tmp_path, response)


@pytest.mark.parametrize("raw", ["0E-8", "0.00000000", "-0.04666000", "NaN", "Infinity"])
def test_zero_negative_or_non_finite_price_fails(tmp_path, raw):
    with pytest.raises(common.FetchError, match="'running_medium' is not a positive amount"):
        _fetch(tmp_path, _response(running_medium=raw))


def test_upstream_http_failure_propagates(tmp_path):
    def failing_get(url, *args, **kwargs):
        raise common.FetchError(f"GET {url} failed: HTTP Error 404: Not Found")

    with pytest.raises(common.FetchError, match="404"):
        exoscale.fetch(common.Context(prices_dir=tmp_path, http_get_json=failing_get))


# --- spec map ---

def _price_key(instance_id):
    """Exoscale's naming: standard.<size> is running_<size>, the rest running_<family>_<size>."""
    family, size = instance_id.split(".", 1)
    size = size.replace("-", "_")
    return f"running_{size}" if family == "standard" else f"running_{family}_{size}"


def test_spec_map_entries_are_complete_and_keyed_by_their_price_key():
    fields = {"id", "name", "vcpu", "ram_gb", "disk_gb", "disk_type", "architecture", "location", "category"}

    assert len(SPECS) == 23
    for key, spec in SPECS.items():
        assert set(spec) == fields, key
        assert key == _price_key(spec["id"])
    assert len({spec["id"] for spec in SPECS.values()}) == len(SPECS)


def test_spec_map_has_no_entry_the_fixture_does_not_price():
    assert set(SPECS) <= set(FIXTURE["eur"])


def test_fixture_is_the_recorded_three_currency_response():
    assert sorted(FIXTURE) == ["chf", "eur", "usd"]
    assert len(FIXTURE["eur"]) == 60
    assert sum(k.startswith("running_") for k in FIXTURE["eur"]) == 52
