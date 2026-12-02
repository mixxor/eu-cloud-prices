"""IONOS Cloud fetcher.

The fixture is the price list as served on 2026-12-02 ("v2026-12-01, Preise
gültig ab 01.12.2026"), cut off after the company footer: only the generic
documentation-platform boilerplate that follows it was dropped.
"""

import json
import urllib.parse
from decimal import Decimal
from pathlib import Path

import jsonschema
import pytest

from scripts.fetchers import common, ionos

ROOT = Path(__file__).parent.parent
SCHEMA = json.loads((ROOT / "prices" / "schema.json").read_text())
FIXTURE = (Path(__file__).parent / "fixtures" / "ionos_price_list.md").read_text(encoding="utf-8")
FLAVORS = json.loads((ROOT / "scripts" / "fetchers" / "data" / "ionos_flavors.json").read_text())

# The four tracked rows, exactly as the fixture spells them.
VCPU_ROW = "| vCPU    | 0,017€ "
VCPU_RAM_ROW = "| 1 GB | 0,0025€ "
CORE_ROW = "| Dedicated Core | 0,04€ "
CORE_RAM_ROW = "| 1 GB | 0,0045€ "

HAND_MAINTAINED_KEYS = {
    "control_plane_cost", "pricing_model", "component_pricing", "load_balancer",
    "block_storage", "egress", "object_storage", "notes", "gpu_instances",
}


def swap(text: str, old: str, new: str, count: int = 1) -> str:
    """Replace ``old``, insisting it occurs exactly ``count`` times, so a test cannot silently edit nothing."""
    assert text.count(old) == count, f"{old!r} occurs {text.count(old)}x, expected {count}"
    return text.replace(old, new)


def ctx_for(text: str, seen: list | None = None) -> common.Context:
    def fake_get_text(url, headers=None, **kwargs):
        if seen is not None:
            seen.append(url)
        return text

    def no_json(*args, **kwargs):
        raise AssertionError("the IONOS fetcher must only read the Markdown price list")

    return common.Context(
        prices_dir=ROOT / "prices",
        http_get_text=fake_get_text,
        http_get_json=no_json,
        http_post_json=no_json,
    )


def fetch(text: str = FIXTURE) -> dict:
    return ionos.fetch(ctx_for(text))


def by_id(payload: dict) -> dict:
    return {inst["id"]: inst for inst in payload["instances"]}


# --- happy path -------------------------------------------------------------


def test_rates_are_read_from_the_managed_kubernetes_tables():
    rates, unknown = ionos.parse_rates(FIXTURE)

    assert rates == {
        "vcpu": {"cpu": Decimal("0.017"), "ram": Decimal("0.0025")},
        "dedicated_core": {"cpu": Decimal("0.04"), "ram": Decimal("0.0045")},
    }
    assert unknown == []


def test_fetch_prices_every_shape_of_the_map():
    payload = fetch()
    instances = by_id(payload)

    assert len(payload["instances"]) == 24
    # map order is file order, so the first automated diff does not reshuffle
    assert [i["id"] for i in payload["instances"]] == list(FLAVORS)

    # 1 x 0.017 + 2 x 0.0025 = 0.022 -> x 730 = 16.06
    assert instances["vcpu-1c-2g"] == {
        "id": "vcpu-1c-2g",
        "name": "vCPU 1C-2G",
        "vcpu": 1,
        "ram_gb": 2,
        "disk_gb": 0,
        "disk_type": "block-storage-required",
        "price_hourly": 0.022,
        "price_monthly": 16.06,
        "currency": "EUR",
        "architecture": "x86",
        "location": "de",
        "category": "shared",
        "notes": "Composable vCPU server. Storage billed separately. Price is CPU+RAM only.",
    }
    # 32 x 0.017 + 128 x 0.0025 = 0.864 -> 630.72
    assert instances["vcpu-32c-128g"]["price_hourly"] == 0.864
    assert instances["vcpu-32c-128g"]["price_monthly"] == 630.72
    assert (instances["vcpu-32c-128g"]["vcpu"], instances["vcpu-32c-128g"]["ram_gb"]) == (32, 128)

    # 1 x 0.04 + 2 x 0.0045 = 0.049 -> 35.77
    assert instances["dedicated-1c-2g"]["price_hourly"] == 0.049
    assert instances["dedicated-1c-2g"]["price_monthly"] == 35.77
    assert instances["dedicated-1c-2g"]["category"] == "dedicated"
    assert instances["dedicated-1c-2g"]["notes"].startswith("Dedicated Core server.")
    # 2 x 0.04 + 8 x 0.0045 = 0.116 (0.08 + 0.036 is 0.11599999999999999 in floats)
    assert instances["dedicated-2c-8g"]["price_hourly"] == 0.116
    assert instances["dedicated-2c-8g"]["price_monthly"] == 84.68
    # 32 x 0.04 + 128 x 0.0045 = 1.856 -> 1354.88
    assert instances["dedicated-32c-128g"]["price_hourly"] == 1.856
    assert instances["dedicated-32c-128g"]["price_monthly"] == 1354.88


def test_key_order_matches_the_hand_written_file():
    for inst in fetch()["instances"]:
        assert list(inst) == [
            "id", "name", "vcpu", "ram_gb", "disk_gb", "disk_type", "price_hourly",
            "price_monthly", "currency", "architecture", "location", "category", "notes",
        ]


def test_disk_is_not_part_of_the_price():
    for inst in fetch()["instances"]:
        assert inst["disk_gb"] == 0
        assert inst["disk_type"] == "block-storage-required"


def test_payload_validates_against_schema():
    payload = fetch()

    jsonschema.validate(payload, SCHEMA, format_checker=jsonschema.FormatChecker())

    props = SCHEMA["$defs"]["instance"]["properties"]
    for inst in payload["instances"]:
        assert inst["currency"] == "EUR"
        assert inst["category"] in props["category"]["enum"]
        assert inst["disk_type"] in props["disk_type"]["enum"]
        assert inst["architecture"] in props["architecture"]["enum"]


def test_payload_has_only_fetcher_owned_keys():
    payload = fetch()

    assert set(payload) == {
        "provider", "fetched_at", "source", "source_url", "manual", "instances", "unknown_plan_codes",
    }
    assert set(payload) <= common.FETCHER_OWNED_KEYS
    assert not set(payload) & HAND_MAINTAINED_KEYS
    assert payload["provider"] == "ionos"
    assert payload["manual"] is False
    assert payload["unknown_plan_codes"] == []


def test_one_request_to_an_allowed_host():
    seen: list[str] = []

    payload = ionos.fetch(ctx_for(FIXTURE, seen))

    assert seen == [ionos.PRICE_LIST_URL]
    assert urllib.parse.urlparse(seen[0]).hostname in common.ALLOWED_HOSTS
    assert payload["source_url"] == ionos.PRICE_LIST_URL


def test_a_month_is_730_hours():
    for inst in fetch()["instances"]:
        assert inst["price_monthly"] == round(inst["price_hourly"] * 730, 2), inst["id"]
        # the hourly price is an exact sum of the listed rates, not a float artefact
        assert inst["price_hourly"] == round(inst["price_hourly"], 4), inst["id"]


def test_monthly_price_rounds_half_up():
    shape = {**FLAVORS["vcpu-1c-2g"], "vcpu": 1, "ram_gb": 0}
    rates = {"vcpu": {"cpu": Decimal("0.0345"), "ram": Decimal("0.0025")}}

    [inst] = ionos.build_instances({"x": shape}, rates)

    # 0.0345 x 730 = 25.185 exactly
    assert inst["price_hourly"] == 0.0345
    assert inst["price_monthly"] == 25.19


def test_a_changed_rate_moves_exactly_the_shapes_that_use_it():
    before = by_id(fetch())
    after = by_id(fetch(swap(FIXTURE, VCPU_ROW, "| vCPU    | 0,02€ ")))

    # 2 x 0.02 + 4 x 0.0025 = 0.05 -> 36.5
    assert after["vcpu-2c-4g"]["price_hourly"] == 0.05
    assert after["vcpu-2c-4g"]["price_monthly"] == 36.5
    for flavor_id, inst in before.items():
        if flavor_id.startswith("dedicated-"):
            assert after[flavor_id] == inst


@pytest.mark.parametrize("cell, expected", [
    ("0,017€", Decimal("0.017")),
    ("0,04 €", Decimal("0.04")),
    ("0.047 €", Decimal("0.047")),  # the page's Confidential VM table uses a dot
    ("3 €", Decimal("3")),
])
def test_price_cell_formats(cell, expected):
    assert ionos._parse_price(cell, "test") == expected


# --- skip rules -------------------------------------------------------------


def test_compute_engine_rows_with_the_same_labels_are_not_read():
    # "#### vCPU-Server" lists "vCPU" and "1 GB" too, at the cheaper IaaS rates.
    assert "#### vCPU-Server" in FIXTURE
    changed = swap(FIXTURE, "| vCPU    | 0,012€ ", "| vCPU    | 9,999€ ")
    changed = swap(changed, "| 1 GB | 0,002€ ", "| 1 GB | 9,999€ ")
    # "#### Dedicated Core-Server" and "#### Confidential VM" have their own "1 GB" rows
    changed = swap(changed, "| 1 GB | 0,0045 € ", "| 1 GB | 9,999 € ")
    changed = swap(changed, "| 1 GB | 0.0050 € ", "| 1 GB | 9.999 € ")

    assert fetch(changed)["instances"] == fetch()["instances"]


def test_savings_plan_rates_are_not_read():
    # 1- and 3-year commitments, listed under the tracked Dedicated Core headline as well
    changed = swap(FIXTURE, "| 1 Dedicated Core | 1 Jahr   | 0,0340 € ", "| 1 Dedicated Core | 1 Jahr   | 0,0001 € ", count=2)
    changed = swap(changed, "| 1 GB RAM         | 3 Jahre  | 0,0027 € ", "| 1 GB RAM         | 3 Jahre  | 0,0001 € ", count=2)

    payload = fetch(changed)

    assert payload["instances"] == fetch()["instances"]
    assert payload["unknown_plan_codes"] == []


def test_non_price_rows_elsewhere_do_not_break_the_parse():
    # "kostenfrei" cells and a non-Markdown hint block exist outside the tracked sections
    assert "kostenfrei" in FIXTURE and "{% hint" in FIXTURE
    assert len(fetch()["instances"]) == 24


def test_new_row_in_a_tracked_table_is_reported_not_priced():
    changed = swap(
        FIXTURE,
        "| Dedicated Core | 0,04€            |        PG J |",
        "| Dedicated Core | 0,04€            |        PG J |\n"
        "| AMD EPYC Turin | 0,042€           |        PG J |",
    )

    payload = fetch(changed)

    assert payload["unknown_plan_codes"] == ["Dedicated Core für Managed Kubernetes / CPU-Typ / AMD EPYC Turin"]
    assert payload["instances"] == fetch()["instances"]
    jsonschema.validate(payload, SCHEMA)


# --- FetchError paths -------------------------------------------------------


@pytest.mark.parametrize("old, new, message", [
    # headline renamed / gone
    ("#### vCPU für Managed Kubernetes", "#### vCPU für MKS", "expected one headline 'vCPU für Managed Kubernetes', found 0"),
    ("#### Dedicated Core für Managed Kubernetes", "#### Dedicated Core", "expected one headline 'Dedicated Core für Managed Kubernetes', found 0"),
    # headline twice: no telling which table is the current one
    ("#### vCPU-Server", "#### vCPU für Managed Kubernetes", "expected one headline 'vCPU für Managed Kubernetes', found 2"),
    # row label changed
    (VCPU_ROW, "| vCPU (shared) | 0,017€ ", "expected one row 'vCPU' in table"),
    (CORE_ROW, "| Dedicated Core Intel | 0,04€ ", "expected one row 'Dedicated Core' in table"),
    (VCPU_RAM_ROW, "| 1 GiB | 0,0025€ ", "expected one row '1 GB' in table"),
    (CORE_RAM_ROW, "| 2 GB | 0,0045€ ", "expected one row '1 GB' in table"),
    # the same label twice
    (VCPU_ROW, "| vCPU    | 0,017€ | PG C1 |\n| vCPU    | 0,019€ ", "expected one row 'vCPU' in table"),
    # no price in the cell
    (VCPU_ROW, "| vCPU    | kostenfrei ", "no parseable price"),
    (VCPU_ROW, "| vCPU    | ", "no parseable price"),
    (VCPU_ROW, "| vCPU    | € 0,017 ", "no parseable price"),
    (CORE_RAM_ROW, "| 1 GB | auf Anfrage ", "no parseable price"),
    # thousands separator: never guessed
    (VCPU_ROW, "| vCPU    | 1.000,00€ ", "not a plain € amount"),
    # other currency, no currency, other unit
    (VCPU_ROW, "| vCPU    | 0,017$ ", "not a plain € amount"),
    (VCPU_ROW, "| vCPU    | 0,017 USD ", "not a plain € amount"),
    (CORE_ROW, "| Dedicated Core | 0,04 CHF ", "not a plain € amount"),
    (VCPU_RAM_ROW, "| 1 GB | 0,0025 ", "not a plain € amount"),
    (VCPU_RAM_ROW, "| 1 GB | 0,0025 €/GB ", "not a plain € amount"),
    # a free core is a parse problem, not a price
    (CORE_ROW, "| Dedicated Core | 0,00€ ", "not positive"),
    # net-price statement gone
    ("Preise sind Nettopreise", "Preise sind Bruttopreise", "no longer states 'Preise sind Nettopreise'"),
])
def test_unexpected_upstream_raises(old, new, message):
    with pytest.raises(common.FetchError, match=message):
        fetch(swap(FIXTURE, old, new))


def test_missing_rate_table_raises():
    # both tracked sections have a "CPU-Typ" table; the Compute Engine ones say "CPU Typ"
    changed = swap(FIXTURE, "| CPU-Typ | Preis pro Stunde ", "| CPU Typ | Preis pro Stunde ")

    with pytest.raises(common.FetchError, match="expected one table 'CPU-Typ' under 'vCPU für Managed Kubernetes', found 0"):
        fetch(changed)


def test_price_column_with_another_unit_raises():
    changed = swap(FIXTURE, "| CPU-Typ | Preis pro Stunde ", "| CPU-Typ | Preis pro 30 Tage ")

    with pytest.raises(common.FetchError, match="no single 'Preis pro Stunde' column"):
        fetch(changed)


def test_table_without_separator_row_raises():
    changed = swap(FIXTURE, "| CPU-Typ | Preis pro Stunde | Preisgruppe |\n| ------- | ---------------- | ----------: |\n", "")

    with pytest.raises(common.FetchError, match="malformed table under 'vCPU für Managed Kubernetes'"):
        fetch(changed)


def test_row_with_a_missing_cell_raises():
    changed = swap(FIXTURE, "| vCPU    | 0,017€           |       PG C1 |", "| vCPU    | 0,017€           |")

    with pytest.raises(common.FetchError, match="different cell count"):
        fetch(changed)


@pytest.mark.parametrize("body", ["", "<html><body>Just a moment...</body></html>", "# IONOS CLOUD GmbH (DE)\n"])
def test_empty_or_foreign_response_raises(body):
    with pytest.raises(common.FetchError):
        fetch(body)


def test_upstream_error_propagates():
    def failing(url, headers=None, **kwargs):
        raise common.FetchError(f"GET {url} failed: HTTP Error 404: Not Found")

    with pytest.raises(common.FetchError, match="404"):
        ionos.fetch(common.Context(prices_dir=ROOT / "prices", http_get_text=failing))


def test_shape_with_unknown_rate_group_raises(monkeypatch):
    flavors = {**FLAVORS, "vcpu-1c-2g": {**FLAVORS["vcpu-1c-2g"], "rate_group": "cube"}}
    monkeypatch.setattr(ionos, "load_flavors", lambda: flavors)

    with pytest.raises(common.FetchError, match="'vcpu-1c-2g' has unknown rate_group 'cube'"):
        fetch()


@pytest.mark.parametrize("field", ["rate_group", "vcpu", "ram_gb", "disk_gb", "name", "category", "location"])
def test_shape_with_a_missing_field_raises(monkeypatch, field):
    shape = {k: v for k, v in FLAVORS["dedicated-4c-8g"].items() if k != field}
    monkeypatch.setattr(ionos, "load_flavors", lambda: {**FLAVORS, "dedicated-4c-8g": shape})

    with pytest.raises(common.FetchError, match=f"'dedicated-4c-8g' is missing '{field}'"):
        fetch()


def test_truncated_map_raises_instead_of_shrinking_the_file(monkeypatch):
    few = dict(list(FLAVORS.items())[: ionos.MIN_INSTANCES - 1])
    monkeypatch.setattr(ionos, "load_flavors", lambda: few)

    with pytest.raises(common.FetchError, match="expected at least 20"):
        fetch()


# --- the hand-kept map ------------------------------------------------------


def test_every_shape_names_a_known_rate_group():
    assert len(FLAVORS) == 24
    for flavor_id, shape in FLAVORS.items():
        assert shape["rate_group"] in ionos.RATE_GROUPS, flavor_id
        # the map carries shapes, never prices
        assert not {"price_hourly", "price_monthly", "currency"} & set(shape), flavor_id
