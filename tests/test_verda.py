import copy
import json
import urllib.parse
from pathlib import Path

import jsonschema
import pytest

from scripts.fetchers import common, verda

ROOT = Path(__file__).parent.parent
SCHEMA = json.loads((ROOT / "prices" / "schema.json").read_text())
FIXTURES = Path(__file__).parent / "fixtures"
# Recorded 2026-12-02 from api.verda.com/v1/instance-types, cut down to 12 of
# the 84 rows; the rows themselves are verbatim.
EUR = json.loads((FIXTURES / "verda_instance_types_eur.json").read_text())
USD = json.loads((FIXTURES / "verda_instance_types_usd.json").read_text())

CONFIDENTIAL = {"1RTXPRO6000.30V.CC", "4B300.120V.CC.AMD", "2B200.60V.CC.INTEL", "CPU.4V.16G.CC"}

HAND_MAINTAINED_KEYS = {
    "load_balancer", "block_storage", "egress", "object_storage",
    "control_plane_cost", "notes", "vat_included", "primary_ip", "snapshots",
}


def make_ctx(eur=EUR, usd=USD, seen=None):
    def stub(url, *args, **kwargs):
        if seen is not None:
            seen.append(url)
        if url == verda.EUR_URL:
            return eur
        if url == verda.USD_URL:
            return usd
        raise AssertionError(f"unexpected URL: {url}")

    return common.Context(prices_dir=ROOT / "prices", http_get_json=stub)


def edited(rows, instance_type, change):
    """A copy of ``rows`` with ``change`` applied to the row for ``instance_type``."""
    rows = copy.deepcopy(rows)
    [row] = [r for r in rows if r["instance_type"] == instance_type]
    change(row)
    return rows


def fin01(row):
    [price] = [p for p in row["location_prices"] if p["location_code"] == "FIN-01"]
    return price


@pytest.fixture
def small_floor(monkeypatch):
    """The fixture holds 3 CPU and 5 GPU types; the real floors are 12 and 30."""
    monkeypatch.setattr(verda, "MIN_INSTANCES", 1)
    monkeypatch.setattr(verda, "MIN_GPU_INSTANCES", 1)


@pytest.fixture
def payload(small_floor):
    return verda.fetch(make_ctx())


def by_id(payload):
    return {i["id"]: i for i in payload["instances"] + payload["gpu_instances"]}


def test_cpu_instance_is_reproduced_field_for_field(payload):
    assert by_id(payload)["cpu-turin-4v-16g"] == {
        "id": "cpu-turin-4v-16g",
        "name": "CPU-TURIN.4V.16G",
        "vcpu": 4,
        "ram_gb": 16,
        "disk_gb": 0,
        "disk_type": "block-storage-required",
        "price_hourly": 0.04406,
        "price_monthly": 32.16,
        "price_spot_hourly": 0.01762,
        "price_usd_hourly": 0.048,
        "currency": "EUR",
        "architecture": "x86",
        "location": "fi-hel",
        "category": "dedicated",
        "range": "CPU Node Turin",
        "cpu_type": "AMD EPYC Turin 9655",
    }


def test_gpu_instance_is_reproduced_field_for_field(payload):
    assert by_id(payload)["8b300-240v"] == {
        "id": "8b300-240v",
        "name": "8B300.240V",
        "vcpu": 240,
        "ram_gb": 2040,
        "disk_gb": 0,
        "gpu": "NVIDIA B300 SXM6 268GB",
        "gpu_count": 8,
        "price_hourly": 96.79,
        "price_monthly": 70656.7,
        "price_spot_hourly": 48.39,
        "price_usd_hourly": 105.4,
        "currency": "EUR",
        "architecture": "x86",
        "location": "fi-hel",
        "category": "gpu",
    }


def test_key_order_matches_the_price_file(payload):
    # the weekly PR diffs the file as text, so a reordered key is a changed line
    assert list(by_id(payload)["cpu-4v-16g"]) == [
        "id", "name", "vcpu", "ram_gb", "disk_gb", "disk_type", "price_hourly", "price_monthly",
        "price_spot_hourly", "price_usd_hourly", "currency", "architecture", "location",
        "category", "range", "cpu_type",
    ]
    assert list(by_id(payload)["1h100-80s-30v"]) == [
        "id", "name", "vcpu", "ram_gb", "disk_gb", "gpu", "gpu_count", "price_hourly",
        "price_monthly", "price_spot_hourly", "price_usd_hourly", "currency", "architecture",
        "location", "category",
    ]


def test_instances_are_split_by_kind_in_upstream_order(payload):
    assert [i["id"] for i in payload["instances"]] == ["cpu-turin-4v-16g", "cpu-4v-16g", "cpu-360v-1440g"]
    assert [i["id"] for i in payload["gpu_instances"]] == [
        "1gb300-32v", "8b300-240v", "1h100-80s-30v", "1v100-4v", "1l40s-20v",
    ]
    assert {i["category"] for i in payload["instances"]} == {"dedicated"}
    assert {i["category"] for i in payload["gpu_instances"]} == {"gpu"}


def test_specs_and_prices_of_further_types(payload):
    instances = by_id(payload)

    h100 = instances["1h100-80s-30v"]
    assert (h100["vcpu"], h100["ram_gb"], h100["gpu"], h100["gpu_count"]) == (30, 120, "NVIDIA H100 SXM5 80GB", 1)
    assert (h100["price_hourly"], h100["price_monthly"]) == (5.056, 3690.88)
    assert (h100["price_spot_hourly"], h100["price_usd_hourly"]) == (2.528, 5.508)

    v100 = instances["1v100-4v"]
    assert (v100["vcpu"], v100["ram_gb"], v100["gpu"]) == (4, 18, "NVIDIA Tesla V100 16GB")
    assert (v100["price_hourly"], v100["price_monthly"]) == (0.246, 179.58)

    genoa = instances["cpu-360v-1440g"]
    assert (genoa["vcpu"], genoa["ram_gb"]) == (360, 1440)
    assert (genoa["price_hourly"], genoa["price_monthly"]) == (3.965, 2894.45)
    assert (genoa["range"], genoa["cpu_type"]) == ("CPU Node (AMD Rome+)", "AMD EPYC Genoa 9654")

    rome = instances["cpu-4v-16g"]
    assert rome["cpu_type"] == "AMD EPYC Rome or Milan 7B12/7B13/7B14"
    assert (rome["price_hourly"], rome["price_monthly"]) == (0.04406, 32.16)


def test_gb300_runs_on_grace_cpus_and_is_arm64(payload):
    instances = by_id(payload)
    assert instances["1gb300-32v"]["architecture"] == "arm64"
    assert {i["architecture"] for iid, i in instances.items() if iid != "1gb300-32v"} == {"x86"}


def test_v100_fixed_nvme_size_is_not_recorded_as_included_disk(payload):
    [row] = [r for r in EUR if r["instance_type"] == "1V100.4V"]
    assert row["storage"] == {"description": "225GB NVME", "size_in_gigabytes": 225}
    assert by_id(payload)["1v100-4v"]["disk_gb"] == 0
    assert "disk_type" not in by_id(payload)["1v100-4v"]


def test_price_is_the_fin01_price_not_another_location(payload):
    [row] = [r for r in EUR if r["instance_type"] == "1L40S.20V"]
    by_location = {p["location_code"]: p["price_per_hour"] for p in row["location_prices"]}
    assert by_location["FIN-01"] == "1.908" and by_location["FIN-02"] == "1.852"
    l40s = by_id(payload)["1l40s-20v"]
    assert (l40s["price_hourly"], l40s["price_spot_hourly"], l40s["price_monthly"]) == (1.908, 0.9542, 1392.84)

    [row] = [r for r in EUR if r["instance_type"] == "1GB300.32V"]
    assert {p["location_code"]: p["price_per_hour"] for p in row["location_prices"]}["us-southwest-1"] == "17.94"
    gb300 = by_id(payload)["1gb300-32v"]
    assert (gb300["price_hourly"], gb300["price_usd_hourly"], gb300["price_monthly"]) == (13.91, 15.16, 10154.3)


def test_deprecated_top_level_price_is_ignored(small_floor):
    def change(row):
        row["price_per_hour"] = "999.9"
        row["spot_price"] = "888.8"

    payload = verda.fetch(make_ctx(eur=edited(EUR, "1GB300.32V", change)))
    assert by_id(payload)["1gb300-32v"]["price_hourly"] == 13.91
    assert by_id(payload)["1gb300-32v"]["price_spot_hourly"] == 6.957


def test_month_is_730_hours(payload):
    assert common.HOURS_PER_MONTH == 730
    for inst in by_id(payload).values():
        assert inst["price_monthly"] == round(inst["price_hourly"] * 730, 2)
        assert inst["price_hourly"] > inst["price_spot_hourly"] > 0
        assert inst["currency"] == "EUR"


def test_payload_validates_against_schema(payload):
    jsonschema.validate(payload, SCHEMA)
    for inst in payload["instances"]:
        jsonschema.validate(inst, SCHEMA["$defs"]["instance"])
    for inst in payload["gpu_instances"]:
        jsonschema.validate(inst, SCHEMA["$defs"]["gpu_instance"])
        # a GPU type must also be a valid plain instance: same enums for category etc.
        jsonschema.validate(inst, SCHEMA["$defs"]["instance"])


def test_payload_holds_only_fetcher_owned_keys(payload):
    assert set(payload) == {
        "provider", "fetched_at", "source", "source_url", "manual",
        "instances", "gpu_instances", "unknown_plan_codes",
    }
    assert set(payload) <= common.FETCHER_OWNED_KEYS
    assert not set(payload) & HAND_MAINTAINED_KEYS
    assert payload["provider"] == "verda"
    assert payload["manual"] is False
    assert payload["source_url"] == "https://api.verda.com/v1/instance-types?currency=eur"


def test_requests_eur_and_usd_from_the_allowed_host():
    seen = []
    with pytest.raises(common.FetchError):  # real floors on the 12-row fixture
        verda.fetch(make_ctx(seen=seen))

    assert seen == [
        "https://api.verda.com/v1/instance-types?currency=eur",
        "https://api.verda.com/v1/instance-types?currency=usd",
    ]
    assert all(urllib.parse.urlparse(u).hostname in common.ALLOWED_HOSTS for u in seen)


# --- scope ---------------------------------------------------------------


def test_confidential_computing_variants_are_skipped(payload):
    in_fixture = {r["instance_type"] for r in EUR if verda.CONFIDENTIAL_TAG in r["best_for"]}
    assert in_fixture == CONFIDENTIAL

    names = {i["name"] for i in by_id(payload).values()}
    assert not names & CONFIDENTIAL
    assert len(names) == len(EUR) - len(CONFIDENTIAL)
    # a known exclusion, not something for a reviewer to look at every week
    assert payload["unknown_plan_codes"] == []


def test_new_size_in_a_tracked_family_is_published_from_upstream_specs(small_floor):
    def as_16x(row):
        row["instance_type"] = "16H100.80S.352V"
        row["gpu"]["number_of_gpus"] = 16
        row["cpu"]["number_of_cores"] = 352
        row["memory"]["size_in_gigabytes"] = 2720

    payload = verda.fetch(make_ctx(
        eur=EUR + edited(EUR, "1H100.80S.30V", as_16x)[2:3],
        usd=USD + edited(USD, "1H100.80S.30V", as_16x)[2:3],
    ))

    new = by_id(payload)["16h100-80s-352v"]
    assert (new["vcpu"], new["ram_gb"], new["gpu_count"], new["architecture"]) == (352, 2720, 16, "x86")
    assert payload["unknown_plan_codes"] == []


@pytest.mark.parametrize("instance_type, change", [
    # a GPU family nobody has looked at yet
    ("1H100.80S.30V", lambda row: row.update(model="Rubin")),
    # a CPU family on a processor without a cpu_type / architecture entry
    ("CPU.4V.16G", lambda row: row["cpu"].update(model="Arm AGI CPU")),
    ("CPU.4V.16G", lambda row: row["cpu"].pop("model")),
    # the confidential tag on a tracked family
    ("1H100.80S.30V", lambda row: row["best_for"].append("Confidential Computing")),
    # a fixed disk on a family that is recorded as booting from a block volume
    ("1H100.80S.30V", lambda row: row.update(storage={"description": "500GB NVME", "size_in_gigabytes": 500})),
    # GPU model without GPUs, CPU model with one
    ("1H100.80S.30V", lambda row: row["gpu"].update(number_of_gpus=0)),
    ("CPU.4V.16G", lambda row: row["gpu"].update(number_of_gpus=1)),
])
def test_types_that_need_review_are_reported_not_published(small_floor, instance_type, change):
    payload = verda.fetch(make_ctx(eur=edited(EUR, instance_type, change)))

    assert payload["unknown_plan_codes"] == [instance_type]
    assert instance_type not in {i["name"] for i in by_id(payload).values()}
    assert len(by_id(payload)) == len(EUR) - len(CONFIDENTIAL) - 1


def test_unknown_plan_codes_are_sorted(small_floor):
    eur = edited(EUR, "CPU.4V.16G", lambda row: row.update(model="CPU Node Venice"))
    eur = edited(eur, "1H100.80S.30V", lambda row: row.update(model="Rubin"))
    assert verda.fetch(make_ctx(eur=eur))["unknown_plan_codes"] == ["1H100.80S.30V", "CPU.4V.16G"]


# --- failures ------------------------------------------------------------


def test_trimmed_fixture_trips_the_real_floors(monkeypatch):
    with pytest.raises(common.FetchError, match="only 3 CPU instance types"):
        verda.fetch(make_ctx())

    monkeypatch.setattr(verda, "MIN_INSTANCES", 1)
    with pytest.raises(common.FetchError, match="only 5 GPU instance types"):
        verda.fetch(make_ctx())


@pytest.mark.parametrize("response", [{"data": EUR}, [], None, "<html>"])
def test_response_that_is_not_a_list_of_types_raises(small_floor, response):
    with pytest.raises(common.FetchError, match="eur response is not a non-empty list"):
        verda.fetch(make_ctx(eur=response))
    with pytest.raises(common.FetchError, match="usd response is not a non-empty list"):
        verda.fetch(make_ctx(usd=response))


def test_entry_without_instance_type_raises(small_floor):
    with pytest.raises(common.FetchError, match="entry without instance_type"):
        verda.fetch(make_ctx(eur=edited(EUR, "1GB300.32V", lambda row: row.pop("instance_type"))))
    with pytest.raises(common.FetchError, match="entry without instance_type"):
        verda.fetch(make_ctx(eur=EUR + ["1GB300.32V"]))


def test_duplicate_instance_type_raises(small_floor):
    with pytest.raises(common.FetchError, match="1GB300.32V is listed twice in the eur response"):
        verda.fetch(make_ctx(eur=EUR + EUR[:1]))


def test_ids_that_collide_raise(small_floor):
    def rename(row):
        row["instance_type"] = "cpu.4v.16g"

    with pytest.raises(common.FetchError, match="two instance types map to the id 'cpu-4v-16g'"):
        verda.fetch(make_ctx(
            eur=EUR + edited(EUR, "CPU.4V.16G", rename)[6:7],
            usd=USD + edited(USD, "CPU.4V.16G", rename)[6:7],
        ))


@pytest.mark.parametrize("currency", ["usd", "gbp", None])
def test_wrong_currency_raises(small_floor, currency):
    eur = edited(EUR, "1GB300.32V", lambda row: row.update(currency=currency))
    with pytest.raises(common.FetchError, match=f"1GB300.32V is priced in {currency!r}, expected 'eur'"):
        verda.fetch(make_ctx(eur=eur))


def test_usd_request_answered_in_eur_raises(small_floor):
    with pytest.raises(common.FetchError, match="is priced in 'eur', expected 'usd'"):
        verda.fetch(make_ctx(usd=EUR))


def test_type_missing_from_the_usd_response_raises(small_floor):
    usd = [r for r in USD if r["instance_type"] != "1L40S.20V"]
    with pytest.raises(common.FetchError, match="1L40S.20V is missing from the usd response"):
        verda.fetch(make_ctx(usd=usd))


@pytest.mark.parametrize("path", [
    ("best_for",), ("model",), ("gpu",), ("storage",), ("location_prices",),
    ("cpu",), ("memory",), ("manufacturer",), ("name",),
    ("gpu", "number_of_gpus"), ("storage", "description"),
    ("cpu", "number_of_cores"), ("memory", "size_in_gigabytes"),
])
def test_missing_key_raises(small_floor, path):
    def drop(row):
        for key in path[:-1]:
            row = row[key]
        del row[path[-1]]

    with pytest.raises(common.FetchError, match=f"1H100.80S.30V has no {'.'.join(path)}"):
        verda.fetch(make_ctx(eur=edited(EUR, "1H100.80S.30V", drop)))


@pytest.mark.parametrize("change, message", [
    (lambda row: row["cpu"].update(number_of_cores=0), "cpu.number_of_cores is 0"),
    (lambda row: row["cpu"].update(number_of_cores="30"), "cpu.number_of_cores is '30'"),
    (lambda row: row["cpu"].update(number_of_cores=30.5), "cpu.number_of_cores is 30.5"),
    (lambda row: row["memory"].update(size_in_gigabytes=None), "memory.size_in_gigabytes is None"),
    (lambda row: row["gpu"].update(number_of_gpus=-1), "gpu.number_of_gpus is -1"),
    (lambda row: row.update(manufacturer=None), "manufacturer is None"),
    (lambda row: row.update(name=""), "name is ''"),
    (lambda row: row.update(model=["H100"]), "model is "),
    (lambda row: row.update(best_for="Confidential Computing"), "best_for is not a list"),
])
def test_unusable_spec_raises(small_floor, change, message):
    with pytest.raises(common.FetchError, match=f"1H100.80S.30V {message}"):
        verda.fetch(make_ctx(eur=edited(EUR, "1H100.80S.30V", change)))


def test_fractional_ram_is_accepted(small_floor):
    eur = edited(EUR, "1V100.4V", lambda row: row["memory"].update(size_in_gigabytes=22.5))
    assert by_id(verda.fetch(make_ctx(eur=eur)))["1v100-4v"]["ram_gb"] == 22.5


def test_tracked_location_absent_raises(small_floor):
    def drop_fin01(row):
        row["location_prices"] = [p for p in row["location_prices"] if p["location_code"] != "FIN-01"]

    with pytest.raises(common.FetchError, match="1L40S.20V has 0 location_prices entries for FIN-01"):
        verda.fetch(make_ctx(eur=edited(EUR, "1L40S.20V", drop_fin01)))
    with pytest.raises(common.FetchError, match="1L40S.20V has 0 location_prices entries for FIN-01"):
        verda.fetch(make_ctx(usd=edited(USD, "1L40S.20V", drop_fin01)))


def test_tracked_location_listed_twice_raises(small_floor):
    eur = edited(EUR, "1L40S.20V", lambda row: row["location_prices"].append(dict(fin01(row))))
    with pytest.raises(common.FetchError, match="1L40S.20V has 2 location_prices entries for FIN-01"):
        verda.fetch(make_ctx(eur=eur))


def test_location_prices_of_another_shape_raises(small_floor):
    eur = edited(EUR, "1L40S.20V", lambda row: row.update(location_prices={"FIN-01": "1.908"}))
    with pytest.raises(common.FetchError, match="1L40S.20V location_prices is not a list"):
        verda.fetch(make_ctx(eur=eur))


@pytest.mark.parametrize("key", ["price_per_hour", "spot_price"])
def test_location_row_without_a_price_raises(small_floor, key):
    eur = edited(EUR, "1L40S.20V", lambda row: fin01(row).pop(key))
    with pytest.raises(common.FetchError, match=f"1L40S.20V has no {key} in FIN-01"):
        verda.fetch(make_ctx(eur=eur))


@pytest.mark.parametrize("bad", ["", "n/a", "1,908", "0", "0.000", "-1.908", "nan", "inf", 1.908, None])
def test_unparseable_price_raises(small_floor, bad):
    eur = edited(EUR, "1L40S.20V", lambda row: fin01(row).update(price_per_hour=bad))
    with pytest.raises(common.FetchError, match="1L40S.20V price_per_hour in FIN-01 is .* not a positive price"):
        verda.fetch(make_ctx(eur=eur))

    eur = edited(EUR, "1L40S.20V", lambda row: fin01(row).update(spot_price=bad))
    with pytest.raises(common.FetchError, match="1L40S.20V spot_price in FIN-01 is .* not a positive price"):
        verda.fetch(make_ctx(eur=eur))

    usd = edited(USD, "1L40S.20V", lambda row: fin01(row).update(price_per_hour=bad))
    with pytest.raises(common.FetchError, match="1L40S.20V price_per_hour in FIN-01 is .* not a positive price"):
        verda.fetch(make_ctx(usd=usd))


def test_bad_price_on_a_skipped_type_does_not_fail_the_run(small_floor):
    eur = edited(EUR, "CPU.4V.16G.CC", lambda row: fin01(row).update(price_per_hour="n/a"))
    assert len(by_id(verda.fetch(make_ctx(eur=eur)))) == 8
