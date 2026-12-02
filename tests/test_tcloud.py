import copy
import json
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import jsonschema
import pytest

from scripts.fetchers import common, tcloud

ROOT = Path(__file__).parent.parent
SCHEMA = json.loads((ROOT / "prices" / "schema.json").read_text())
FIXTURES = Path(__file__).parent / "fixtures"

# The fixtures are the recorded answers of the four service queries with most
# rows removed. What they keep: 12 ECS and 9 GPU flavors plus rows to skip.
FIXTURE_INSTANCES = 12
FIXTURE_GPU_INSTANCES = 9

HAND_MAINTAINED_KEYS = {
    "control_plane_cost", "load_balancer", "block_storage", "object_storage",
    "egress", "primary_ip", "snapshots", "notes", "vat_included",
}


def _recorded(service):
    return json.loads((FIXTURES / f"tcloud_{service}.json").read_text())


def _set_rows(page, service, rows):
    page["response"]["result"][service] = rows
    page["response"]["stats"]["count"] = len(rows)
    page["response"]["stats"]["recordsCount"] = len(rows)


def _pages():
    """Recorded answers, with stats.count lowered to the rows the fixture kept."""
    pages = {}
    for service in tcloud.SERVICES:
        page = _recorded(service)
        _set_rows(page, service, page["response"]["result"][service])
        pages[service] = page
    return pages


def _rows(pages, service):
    return pages[service]["response"]["result"][service]


def _row(pages, service, flavor, os_unit="Open Linux"):
    return next(r for r in _rows(pages, service) if r["opiFlavour"] == flavor and r["osUnit"] == os_unit)


def _ctx(tmp_path, pages, calls=None):
    """Fake ctx. ``pages[service]`` is one answer, or a tuple of answers served in call order."""
    served = {service: 0 for service in pages}

    def fake_get(url, headers=None):
        if calls is not None:
            calls.append(url)
        service = parse_qs(urlparse(url).query)["serviceName"][0]
        answer = pages[service]
        if isinstance(answer, tuple):
            answer = answer[served[service]]
            served[service] += 1
        return copy.deepcopy(answer)

    return common.Context(prices_dir=tmp_path, http_get_json=fake_get)


def _fetch(tmp_path, monkeypatch, pages=None, calls=None):
    """fetch() with the floors lowered to what the trimmed fixtures contain."""
    monkeypatch.setattr(tcloud, "MIN_INSTANCES", FIXTURE_INSTANCES)
    monkeypatch.setattr(tcloud, "MIN_GPU_INSTANCES", FIXTURE_GPU_INSTANCES)
    return tcloud.fetch(_ctx(tmp_path, pages or _pages(), calls))


def _by_id(payload, key="instances"):
    return {entry["id"]: entry for entry in payload[key]}


# --- happy path -------------------------------------------------------------


def test_fetch_reads_specs_and_prices_from_the_open_linux_rows(tmp_path, monkeypatch):
    payload = _fetch(tmp_path, monkeypatch)

    assert [i["id"] for i in payload["instances"]] == [
        "s9.medium.4", "s9.large.4", "s9.8xlarge.4", "s9.medium.2", "s9.16xlarge.1",
        "c9.large.2", "c9.48xlarge.2", "c9.large.4", "c9.32xlarge.4",
        "m9.medium.8", "m9.48xlarge.8", "m9.144xlarge.8",
    ]
    by_id = _by_id(payload)
    assert by_id["s9.medium.4"] == {
        "id": "s9.medium.4",
        "name": "s9.medium.4",
        "vcpu": 1,
        "ram_gb": 4,
        "disk_gb": 0,
        "disk_type": "block-storage-required",
        "price_hourly": 0.05247,
        "price_monthly": 38.3,
        "currency": "EUR",
        "architecture": "x86",
        "location": "eu-de",
        "category": "general",
        "range": "General Purpose s9 (1:4)",
        "cpu_type": "6th Gen Intel Xeon Scalable (per T Cloud release notes)",
        "product_id": "OTC_S9M4_LI",
    }
    # 376 GiB for 192 vCPU: RAM is what the row says, not vCPU x ratio
    assert by_id["c9.48xlarge.2"] == {
        "id": "c9.48xlarge.2",
        "name": "c9.48xlarge.2",
        "vcpu": 192,
        "ram_gb": 376,
        "disk_gb": 0,
        "disk_type": "block-storage-required",
        "price_hourly": 13.22,
        "price_monthly": 9650.6,
        "currency": "EUR",
        "architecture": "x86",
        "location": "eu-de",
        "category": "dedicated",
        "range": "Dedicated General Purpose c9 (1:2)",
        "cpu_type": "6th Gen Intel Xeon Scalable (per T Cloud release notes)",
        "product_id": "OTC_C948XL2_LI",
    }
    assert by_id["m9.144xlarge.8"] == {
        "id": "m9.144xlarge.8",
        "name": "m9.144xlarge.8",
        "vcpu": 384,
        "ram_gb": 3072,
        "disk_gb": 0,
        "disk_type": "block-storage-required",
        "price_hourly": 35.47,
        "price_monthly": 25893.1,
        "currency": "EUR",
        "architecture": "x86",
        "location": "eu-de",
        "category": "memory",
        "range": "Memory-optimized m9 (1:8)",
        "cpu_type": "6th Gen Intel Xeon Scalable (per T Cloud release notes)",
        "product_id": "OTC_M9144XL8_LI",
    }
    assert (by_id["s9.16xlarge.1"]["vcpu"], by_id["s9.16xlarge.1"]["ram_gb"]) == (64, 64)
    assert by_id["s9.16xlarge.1"]["range"] == "General Purpose s9 (1:1)"
    assert by_id["s9.medium.2"]["price_hourly"] == 0.047205
    assert by_id["s9.medium.2"]["price_monthly"] == 34.46
    assert by_id["c9.32xlarge.4"]["price_monthly"] == 8030.0
    assert by_id["m9.48xlarge.8"]["ram_gb"] == 1504


def test_gpu_flavors_take_model_and_count_from_the_row(tmp_path, monkeypatch):
    payload = _fetch(tmp_path, monkeypatch)

    assert [g["id"] for g in payload["gpu_instances"]] == [
        "p2v.2xlarge.8", "p3.16xlarge.8", "g6.10xlarge.7", "pi2.3xlarge.4", "pi5e.24xlarge.4",
        "g7.24xlarge.8", "p5s.20xlarge.12", "p5s.40xlarge.12", "p5e.10xlarge.12",
    ]
    gpus = _by_id(payload, "gpu_instances")
    assert gpus["p2v.2xlarge.8"] == {
        "id": "p2v.2xlarge.8",
        "name": "p2v.2xlarge.8",
        "vcpu": 8,
        "ram_gb": 64,
        "gpu": "NVIDIA V100",
        "gpu_count": 1,
        "price_hourly": 3.11,
        "price_monthly": 2270.3,
        "currency": "EUR",
        "architecture": "x86",
        "location": "eu-de",
        "category": "gpu",
        "product_id": "OTC_P2V2XL8_LI",
    }
    # "6 x L4 GPU" and "2 x H100 NVL": the count is not derivable from the size
    assert (gpus["pi5e.24xlarge.4"]["gpu"], gpus["pi5e.24xlarge.4"]["gpu_count"]) == ("NVIDIA L4", 6)
    assert (gpus["p5e.10xlarge.12"]["gpu"], gpus["p5e.10xlarge.12"]["gpu_count"]) == ("NVIDIA H100 NVL", 2)
    assert (gpus["p3.16xlarge.8"]["gpu"], gpus["p3.16xlarge.8"]["gpu_count"]) == ("NVIDIA A100", 8)
    assert (gpus["g6.10xlarge.7"]["vcpu"], gpus["g6.10xlarge.7"]["ram_gb"]) == (40, 280)
    assert gpus["p5s.20xlarge.12"]["price_hourly"] == 20.89
    assert gpus["p5s.20xlarge.12"]["price_monthly"] == 15249.7
    assert gpus["p5s.40xlarge.12"]["price_hourly"] == 41.79
    assert gpus["p5s.40xlarge.12"]["price_monthly"] == 30506.7
    assert gpus["pi2.3xlarge.4"]["price_monthly"] == 650.43
    assert payload["unknown_plan_codes"] == []


def test_payload_validates_against_the_schema(tmp_path, monkeypatch):
    payload = _fetch(tmp_path, monkeypatch)

    jsonschema.validate(payload, SCHEMA)
    instance_schema = {**SCHEMA["$defs"]["instance"], "$defs": SCHEMA["$defs"]}
    for instance in payload["instances"]:
        jsonschema.validate(instance, instance_schema)
    # the closed enums also apply to the GPU entries' shared fields
    props = SCHEMA["$defs"]["instance"]["properties"]
    for entry in payload["instances"] + payload["gpu_instances"]:
        assert entry["category"] in props["category"]["enum"]
        assert entry["architecture"] in props["architecture"]["enum"]
        assert entry["currency"] in props["currency"]["enum"]


def test_payload_has_only_the_fetcher_owned_keys(tmp_path, monkeypatch):
    payload = _fetch(tmp_path, monkeypatch)

    assert set(payload) == {
        "provider", "fetched_at", "source", "source_url", "manual",
        "instances", "gpu_instances", "unknown_plan_codes",
    }
    assert set(payload) <= common.FETCHER_OWNED_KEYS
    assert not set(payload) & HAND_MAINTAINED_KEYS
    assert payload["provider"] == "tcloud"
    assert payload["manual"] is False
    assert urlparse(payload["source_url"]).hostname in common.ALLOWED_HOSTS


def test_month_is_730_hours(tmp_path, monkeypatch):
    payload = _fetch(tmp_path, monkeypatch)

    assert common.HOURS_PER_MONTH == 730
    for entry in payload["instances"] + payload["gpu_instances"]:
        assert entry["price_monthly"] == pytest.approx(entry["price_hourly"] * 730, abs=0.005)
        assert entry["price_monthly"] == round(entry["price_monthly"], 2)
    # 0.05247 x 720 would be 37.78
    assert _by_id(payload)["s9.medium.4"]["price_monthly"] == 38.3


def test_monthly_price_is_rounded_half_up_in_decimal(tmp_path, monkeypatch):
    pages = _pages()
    # 0.0015 x 730 = 1.095 exactly; binary float rounding would give 1.09
    _row(pages, "ecs", "s9.medium.4")["priceAmount"] = "0.001500 EUR"

    assert _by_id(_fetch(tmp_path, monkeypatch, pages))["s9.medium.4"]["price_monthly"] == 1.1


def test_price_with_thousands_separator_is_read(tmp_path, monkeypatch):
    pages = _pages()
    # the API formats large amounts like its reserved columns: "4,050.000000 EUR"
    _row(pages, "gpu", "p5s.40xlarge.12")["priceAmount"] = "1,041.790000 EUR"

    entry = _by_id(_fetch(tmp_path, monkeypatch, pages), "gpu_instances")["p5s.40xlarge.12"]
    assert entry["price_hourly"] == 1041.79
    assert entry["price_monthly"] == 760506.7


def test_reserved_term_prices_are_not_used(tmp_path, monkeypatch):
    pages = _pages()
    row = _row(pages, "ecs", "s9.medium.4")
    assert row["R12"] != "0.000000 EUR"  # the row does carry a 12-month price
    for column in ("R12", "R24", "R36", "RU12", "RU24", "RU36"):
        row[column] = "999.000000 EUR"

    assert _by_id(_fetch(tmp_path, monkeypatch, pages))["s9.medium.4"]["price_monthly"] == 38.3


def test_one_request_per_service_for_region_eu_de(tmp_path, monkeypatch):
    calls = []
    _fetch(tmp_path, monkeypatch, calls=calls)

    assert calls == [
        f"https://calculator.otc-service.com/en/open-telekom-price-api/?serviceName={service}&region=eu-de&limitFrom=0"
        for service in ("ecs", "ecsnoc", "memo", "gpu")
    ]
    for url in calls:
        assert urlparse(url).hostname in common.ALLOWED_HOSTS


# --- skip rules -------------------------------------------------------------


def test_other_operating_systems_are_skipped(tmp_path, monkeypatch):
    pages = _pages()
    windows = _row(pages, "ecs", "s9.medium.4", "Windows")
    oracle = _row(pages, "ecs", "s9.medium.4", "Oracle Linux")
    assert windows["priceAmount"] != _row(pages, "ecs", "s9.medium.4")["priceAmount"]

    payload = _fetch(tmp_path, monkeypatch, pages)

    ids = [i["id"] for i in payload["instances"]]
    assert ids.count("s9.medium.4") == 1
    product_ids = {e["product_id"] for e in payload["instances"] + payload["gpu_instances"]}
    assert windows["id"] not in product_ids and oracle["id"] not in product_ids
    assert _row(pages, "gpu", "p2v.2xlarge.8", "Windows")["id"] not in product_ids
    assert _row(pages, "ecsnoc", "c9.large.2", "SUSE Linux")["id"] not in product_ids
    assert _row(pages, "memo", "m9.medium.8", "RedHat Linux")["id"] not in product_ids


def test_older_generations_bare_metal_and_fractional_gpu_are_skipped_not_reported(tmp_path, monkeypatch):
    pages = _pages()
    excluded = {
        "ecs": ["s3.medium.1", "s7n.medium.2"],
        "ecsnoc": ["c7t.28xlarge.4", "c4.large.2"],
        "memo": ["m4.medium.8", "m7n.large.8"],
        "gpu": ["g7v.2xlarge.8"],
    }
    for service, flavors in excluded.items():
        for flavor in flavors:
            assert _row(pages, service, flavor)["osUnit"] == "Open Linux"  # present in the fixture

    payload = _fetch(tmp_path, monkeypatch, pages)

    ids = {e["id"] for e in payload["instances"] + payload["gpu_instances"]}
    for flavors in excluded.values():
        assert not ids & set(flavors)
    assert payload["unknown_plan_codes"] == []
    assert _row(pages, "gpu", "g7v.2xlarge.8")["additionalText"] == "1/6 x A40 GPU"


def test_volume_rows_are_skipped(tmp_path, monkeypatch):
    pages = _pages()
    assert _row(pages, "ecs", "vss.sas", "Standard")["unit"] == "GB"

    payload = _fetch(tmp_path, monkeypatch, pages)

    ids = {e["id"] for e in payload["instances"] + payload["gpu_instances"]}
    assert not {i for i in ids if i.startswith("vss.")}
    assert len(payload["instances"]) == FIXTURE_INSTANCES
    assert len(payload["gpu_instances"]) == FIXTURE_GPU_INSTANCES


# --- reported for review instead of guessed ----------------------------------


def test_flavor_of_an_unknown_family_is_reported_not_published(tmp_path, monkeypatch):
    pages = _pages()
    for service, flavor, family, new in (
        ("ecs", "s3.medium.1", "s10", "s10.medium.1"),
        ("gpu", "g7v.2xlarge.8", "p6", "p6.2xlarge.8"),
    ):
        row = _row(pages, service, flavor)
        row["serviceType"], row["opiFlavour"] = family, new

    payload = _fetch(tmp_path, monkeypatch, pages)

    assert payload["unknown_plan_codes"] == ["p6.2xlarge.8", "s10.medium.1"]
    ids = {e["id"] for e in payload["instances"] + payload["gpu_instances"]}
    assert not ids & {"p6.2xlarge.8", "s10.medium.1"}


def test_ecs_family_showing_up_in_the_gpu_service_is_not_published_as_gpu(tmp_path, monkeypatch):
    pages = _pages()
    _row(pages, "gpu", "g7v.2xlarge.8")["serviceType"] = "s9"

    payload = _fetch(tmp_path, monkeypatch, pages)

    assert payload["unknown_plan_codes"] == ["g7v.2xlarge.8"]
    assert len(payload["gpu_instances"]) == FIXTURE_GPU_INSTANCES


@pytest.mark.parametrize("field, value", [
    ("productCategory", "General Purpose vCPU:RAM 1:8 s9.*.8"),  # ratio group without a range label
    ("vCpu", ""),
    ("vCpu", "0"),
    ("vCpu", "2 vCPUs"),
    ("ram", ""),
    ("ram", "4096 MiB"),
    ("ram", None),
])
def test_tracked_flavor_without_authoritative_fields_is_reported(tmp_path, monkeypatch, field, value):
    pages = _pages()
    _row(pages, "ecs", "s9.large.4")[field] = value
    # one flavor short of the fixture count
    monkeypatch.setattr(tcloud, "MIN_INSTANCES", FIXTURE_INSTANCES - 1)
    monkeypatch.setattr(tcloud, "MIN_GPU_INSTANCES", FIXTURE_GPU_INSTANCES)

    payload = tcloud.fetch(_ctx(tmp_path, pages))

    assert payload["unknown_plan_codes"] == ["s9.large.4"]
    assert "s9.large.4" not in _by_id(payload)
    assert len(payload["instances"]) == FIXTURE_INSTANCES - 1


@pytest.mark.parametrize("fields", [
    {"additionalText": "1/2 x A40 GPU"},                       # fractional share
    {"additionalText": ""},
    {"additionalText": "2 x A40 GPU", "storageType": "T4"},     # the two GPU fields disagree
    {"additionalText": "2 x H200 GPU", "storageType": "H200"},  # model not in GPU_MODELS
    {"additionalText": "0 x A40 GPU"},
    {"storageType": ""},
])
def test_gpu_flavor_without_a_clear_gpu_spec_is_reported(tmp_path, monkeypatch, fields):
    pages = _pages()
    _row(pages, "gpu", "g7.24xlarge.8").update(fields)
    monkeypatch.setattr(tcloud, "MIN_INSTANCES", FIXTURE_INSTANCES)
    monkeypatch.setattr(tcloud, "MIN_GPU_INSTANCES", FIXTURE_GPU_INSTANCES - 1)

    payload = tcloud.fetch(_ctx(tmp_path, pages))

    assert payload["unknown_plan_codes"] == ["g7.24xlarge.8"]
    assert "g7.24xlarge.8" not in _by_id(payload, "gpu_instances")


def test_fractional_ram_is_kept_as_a_number(tmp_path, monkeypatch):
    pages = _pages()
    _row(pages, "ecs", "s9.medium.2")["ram"] = "0.5 GiB"

    entry = _by_id(_fetch(tmp_path, monkeypatch, pages))["s9.medium.2"]
    assert entry["ram_gb"] == 0.5
    assert isinstance(_by_id(_fetch(tmp_path, monkeypatch))["s9.medium.2"]["ram_gb"], int)


# --- FetchError: rows --------------------------------------------------------


@pytest.mark.parametrize("field, value, message", [
    ("currency", "USD", "unknown currency 'USD'"),
    ("priceAmount", "0.052470 USD", "unparseable price"),
    ("priceAmount", "n/a", "unparseable price"),
    ("priceAmount", "", "unparseable price"),
    ("priceAmount", None, "unparseable price"),
    ("priceAmount", 0.05247, "unparseable price"),
    ("priceAmount", "0,052470 EUR", "unparseable price"),
    ("priceAmount", "0.000000 EUR", "price is '0.000000 EUR'"),
    ("unit", "GB", "price unit is 'GB'"),
    ("unit", "month", "price unit is 'month'"),
    ("region", "eu-nl", "is for region 'eu-nl'"),
    ("opiFlavour", "", "has no flavor name"),
])
def test_unusable_row_of_a_tracked_flavor_raises(tmp_path, monkeypatch, field, value, message):
    pages = _pages()
    _row(pages, "ecs", "s9.large.4")[field] = value

    with pytest.raises(common.FetchError, match=message):
        _fetch(tmp_path, monkeypatch, pages)


@pytest.mark.parametrize("field", [
    "id", "opiFlavour", "osUnit", "currency", "priceAmount", "unit", "vCpu", "ram",
    "serviceType", "productCategory", "region",
])
def test_row_missing_a_field_raises(tmp_path, monkeypatch, field):
    pages = _pages()
    del _row(pages, "ecs", "s9.large.4")[field]

    with pytest.raises(common.FetchError, match=f"has no field '{field}'"):
        _fetch(tmp_path, monkeypatch, pages)


@pytest.mark.parametrize("field", ["additionalText", "storageType"])
def test_gpu_row_missing_a_gpu_field_raises(tmp_path, monkeypatch, field):
    pages = _pages()
    del _row(pages, "gpu", "g7.24xlarge.8")[field]

    with pytest.raises(common.FetchError, match=f"has no field '{field}'"):
        _fetch(tmp_path, monkeypatch, pages)


def test_row_of_another_region_raises_even_if_it_would_be_skipped(tmp_path, monkeypatch):
    pages = _pages()
    _row(pages, "ecs", "s9.medium.4", "Windows")["region"] = "eu-nl"

    with pytest.raises(common.FetchError, match="region 'eu-nl', not eu-de"):
        _fetch(tmp_path, monkeypatch, pages)


def test_flavor_listed_twice_raises(tmp_path, monkeypatch):
    pages = _pages()
    rows = _rows(pages, "ecsnoc")
    duplicate = dict(_row(pages, "ecsnoc", "c9.large.2"), priceAmount="0.200000 EUR")
    _set_rows(pages["ecsnoc"], "ecsnoc", rows + [duplicate])

    with pytest.raises(common.FetchError, match="c9.large.2 is listed twice"):
        _fetch(tmp_path, monkeypatch, pages)


def test_row_that_is_not_an_object_raises(tmp_path, monkeypatch):
    pages = _pages()
    _set_rows(pages["memo"], "memo", _rows(pages, "memo") + ["m9.large.8"])

    with pytest.raises(common.FetchError, match="memo: row is not an object"):
        _fetch(tmp_path, monkeypatch, pages)


# --- FetchError: floors -------------------------------------------------------


def test_trimmed_list_is_below_the_real_floor(tmp_path):
    assert tcloud.MIN_INSTANCES > FIXTURE_INSTANCES

    with pytest.raises(common.FetchError, match="only 12 T Cloud ECS flavors found, expected at least 30"):
        tcloud.fetch(_ctx(tmp_path, _pages()))


def test_too_few_gpu_flavors_raises(tmp_path, monkeypatch):
    monkeypatch.setattr(tcloud, "MIN_INSTANCES", FIXTURE_INSTANCES)
    assert tcloud.MIN_GPU_INSTANCES > FIXTURE_GPU_INSTANCES

    with pytest.raises(common.FetchError, match="only 9 T Cloud GPU flavors found, expected at least 20"):
        tcloud.fetch(_ctx(tmp_path, _pages()))


@pytest.mark.parametrize("service, family", [("ecs", "s9"), ("ecsnoc", "c9"), ("memo", "m9")])
def test_service_without_its_tracked_family_raises(tmp_path, monkeypatch, service, family):
    pages = _pages()
    _set_rows(pages[service], service, [r for r in _rows(pages, service) if r["serviceType"] != family])

    with pytest.raises(common.FetchError, match=f"service {service}: no tracked Open Linux flavor"):
        _fetch(tmp_path, monkeypatch, pages)


def test_gpu_service_with_only_other_operating_systems_raises(tmp_path, monkeypatch):
    pages = _pages()
    _set_rows(pages["gpu"], "gpu", [r for r in _rows(pages, "gpu") if r["osUnit"] != "Open Linux"])

    with pytest.raises(common.FetchError, match="service gpu: no tracked Open Linux flavor"):
        _fetch(tmp_path, monkeypatch, pages)


# --- FetchError: answer envelope and paging -----------------------------------


@pytest.mark.parametrize("answer", [{}, [], None, {"response": []}, {"response": "error"}])
def test_answer_without_response_object_raises(tmp_path, monkeypatch, answer):
    pages = _pages()
    pages["ecs"] = answer

    with pytest.raises(common.FetchError, match="service ecs: no 'response' object"):
        _fetch(tmp_path, monkeypatch, pages)


def test_api_error_answer_raises(tmp_path, monkeypatch):
    pages = _pages()
    # shape of the real answer to an invalid serviceName (sent with HTTP 500)
    pages["memo"] = {"response": {
        "httpCode": 500,
        "code": "Error",
        "errorCode": "4000",
        "message": "Validation error",
        "validationErrors": ['The parameter "serviceName" has no valid service name value'],
    }}

    with pytest.raises(common.FetchError, match="service memo: API answered 'Error': 'Validation error'"):
        _fetch(tmp_path, monkeypatch, pages)


@pytest.mark.parametrize("mutate", [
    lambda response: response.pop("stats"),
    lambda response: response.update(stats=[]),
    lambda response: response["stats"].pop("count"),
    lambda response: response["stats"].pop("maxPages"),
    lambda response: response["stats"].pop("recordsPerPage"),
    lambda response: response["stats"].pop("currentPage"),
    lambda response: response["stats"].update(maxPages="many"),
])
def test_unusable_paging_stats_raise(tmp_path, monkeypatch, mutate):
    pages = _pages()
    mutate(pages["ecsnoc"]["response"])

    with pytest.raises(common.FetchError, match="service ecsnoc: unusable paging stats"):
        _fetch(tmp_path, monkeypatch, pages)


@pytest.mark.parametrize("mutate", [
    lambda response: response.pop("result"),
    # the real answer for an offset past the end: "result": []
    lambda response: response.update(result=[]),
    lambda response: response.update(result={"gpu": []}),
    lambda response: response.update(result={"ecs": response["result"]["gpu"]}),
    lambda response: response.update(result={"gpu": {"rows": []}}),
])
def test_answer_without_rows_raises(tmp_path, monkeypatch, mutate):
    pages = _pages()
    mutate(pages["gpu"]["response"])

    with pytest.raises(common.FetchError, match="service gpu: page 1 has no rows"):
        _fetch(tmp_path, monkeypatch, pages)


def test_fewer_rows_than_the_api_reports_raises(tmp_path, monkeypatch):
    pages = _pages()
    # the fixture as recorded: stats.count still counts the rows trimmed away
    pages["ecs"] = _recorded("ecs")
    assert pages["ecs"]["response"]["stats"]["count"] == 400

    with pytest.raises(common.FetchError, match="service ecs: got 10 rows, API reports 400"):
        _fetch(tmp_path, monkeypatch, pages)


def _two_pages(service, per_page):
    rows = _recorded(service)["response"]["result"][service]
    answers = []
    for number, chunk in enumerate((rows[:per_page], rows[per_page:]), start=1):
        answer = _recorded(service)
        answer["response"]["result"][service] = chunk
        answer["response"]["stats"].update(
            count=len(rows), recordsCount=len(chunk), maxPages=2, recordsPerPage=per_page, currentPage=number,
        )
        answers.append(answer)
    return tuple(answers)


def test_paging_follows_the_row_offset(tmp_path, monkeypatch):
    pages = _pages()
    pages["ecsnoc"] = _two_pages("ecsnoc", per_page=5)
    calls = []

    payload = _fetch(tmp_path, monkeypatch, pages, calls)

    ecsnoc_calls = [u for u in calls if "serviceName=ecsnoc&" in u]
    assert [parse_qs(urlparse(u).query)["limitFrom"] for u in ecsnoc_calls] == [["0"], ["5"]]
    assert len(calls) == 5
    # rows of both pages are used: c9.large.2 is on page 1, c9.32xlarge.4 on page 2
    assert [i["id"] for i in payload["instances"] if i["category"] == "dedicated"] == [
        "c9.large.2", "c9.48xlarge.2", "c9.large.4", "c9.32xlarge.4",
    ]


def test_same_page_served_twice_raises(tmp_path, monkeypatch):
    pages = _pages()
    first, _ = _two_pages("ecsnoc", per_page=5)
    pages["ecsnoc"] = (first, first)

    with pytest.raises(common.FetchError, match="service ecsnoc: asked for page 2, got page 1"):
        _fetch(tmp_path, monkeypatch, pages)


def test_paging_that_never_ends_raises(tmp_path, monkeypatch):
    pages = _pages()
    first, _ = _two_pages("ecsnoc", per_page=5)
    endless = []
    for number in range(1, tcloud.MAX_PAGES + 2):
        answer = copy.deepcopy(first)
        answer["response"]["stats"].update(currentPage=number, maxPages=999)
        endless.append(answer)
    pages["ecsnoc"] = tuple(endless)
    calls = []

    with pytest.raises(common.FetchError, match=f"did not finish within {tcloud.MAX_PAGES} pages"):
        _fetch(tmp_path, monkeypatch, pages, calls)
    assert len([u for u in calls if "serviceName=ecsnoc&" in u]) == tcloud.MAX_PAGES


def test_upstream_failure_is_not_swallowed(tmp_path, monkeypatch):
    def failing_get(url, headers=None):
        raise common.FetchError(f"GET {url} failed: HTTP Error 500")

    monkeypatch.setattr(tcloud, "MIN_INSTANCES", FIXTURE_INSTANCES)
    with pytest.raises(common.FetchError, match="HTTP Error 500"):
        tcloud.fetch(common.Context(prices_dir=tmp_path, http_get_json=failing_get))


# --- tables -------------------------------------------------------------------


def test_tables_only_use_schema_enum_values():
    props = SCHEMA["$defs"]["instance"]["properties"]
    assert set(tcloud.ECS_FAMILIES.values()) <= set(props["category"]["enum"])
    assert "gpu" in props["category"]["enum"]
    assert tcloud.ARCHITECTURE in props["architecture"]["enum"]
    assert "block-storage-required" in props["disk_type"]["enum"]


def test_tracked_and_excluded_families_do_not_overlap():
    tracked = set(tcloud.ECS_FAMILIES) | tcloud.GPU_FAMILIES
    assert not tracked & tcloud.EXCLUDED_FAMILIES
    assert not set(tcloud.ECS_FAMILIES) & tcloud.GPU_FAMILIES
