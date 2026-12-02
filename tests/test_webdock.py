import copy
import json
import urllib.parse
from pathlib import Path

import jsonschema
import pytest

from scripts.fetchers import common, webdock

ROOT = Path(__file__).parent.parent
SCHEMA = json.loads((ROOT / "prices" / "schema.json").read_text())
# Recorded 2026-12-01 from https://api.webdock.io/v1/profiles?locationId=dk, untrimmed.
FIXTURE = json.loads((Path(__file__).parent / "fixtures" / "webdock_profiles_dk.json").read_text())
PROFILE_MAP = webdock.load_profile_map()

ESSENTIAL = "vps-xeon-essential-2025"
ADVANCED = "vps-epyc-advanced-2025"
PRO = "vps-epyc-pro-2025"


def _fetch(response, calls=None):
    def stub(url, *args, **kwargs):
        if calls is not None:
            calls.append((url, args, kwargs))
        return copy.deepcopy(response)

    return webdock.fetch(common.Context(prices_dir=Path("prices"), http_get_json=stub))


def _profiles(mutate=None, slug=PRO):
    """The fixture, with ``mutate`` applied to the profile ``slug``."""
    profiles = copy.deepcopy(FIXTURE)
    if mutate is not None:
        mutate(next(p for p in profiles if p["slug"] == slug))
    return profiles


# --- happy path -------------------------------------------------------------

def test_fixture_reproduces_the_tracked_instances_exactly():
    payload = _fetch(FIXTURE)

    assert payload["instances"] == [
        {
            "id": "essential", "name": "Essential", "vcpu": 1, "ram_gb": 2, "disk_gb": 15,
            "disk_type": "ssd", "price_hourly": 0.0029, "price_monthly": 2.15,
            "currency": "EUR", "architecture": "x86", "location": "dk",
            "category": "standard", "bandwidth_tb": 1,
        },
        {
            "id": "advanced", "name": "Advanced", "vcpu": 1, "ram_gb": 2, "disk_gb": 15,
            "disk_type": "nvme", "price_hourly": 0.0059, "price_monthly": 4.3,
            "currency": "EUR", "architecture": "x86", "location": "dk",
            "category": "standard", "bandwidth_tb": 1,
        },
        {
            "id": "pro", "name": "Pro", "vcpu": 6, "ram_gb": 10, "disk_gb": 40,
            "disk_type": "nvme", "price_hourly": 0.0268, "price_monthly": 19.6,
            "currency": "EUR", "architecture": "x86", "location": "dk",
            "category": "standard", "bandwidth_tb": 7,
        },
    ]
    # key order is what lands in the file
    assert list(payload["instances"][0]) == [
        "id", "name", "vcpu", "ram_gb", "disk_gb", "disk_type", "price_hourly",
        "price_monthly", "currency", "architecture", "location", "category", "bandwidth_tb",
    ]
    assert payload["unknown_plan_codes"] == []


def test_payload_envelope_and_single_request_to_an_allowed_host():
    calls = []
    payload = _fetch(FIXTURE, calls)

    assert [url for url, _, _ in calls] == ["https://api.webdock.io/v1/profiles?locationId=dk"]
    assert urllib.parse.urlparse(calls[0][0]).hostname in common.ALLOWED_HOSTS
    assert payload["provider"] == "webdock"
    assert payload["manual"] is False
    assert payload["source"] == payload["source_url"] == webdock.BASE_URL
    assert payload["fetched_at"].endswith("Z")


def test_payload_has_only_fetcher_owned_keys():
    payload = _fetch(FIXTURE)

    assert set(payload) == {
        "provider", "fetched_at", "source", "source_url", "manual", "instances",
        "unknown_plan_codes",
    }
    assert set(payload) <= common.FETCHER_OWNED_KEYS
    for hand_kept in ("load_balancer", "block_storage", "egress", "object_storage",
                      "control_plane_cost", "extras", "notes", "vat_included"):
        assert hand_kept not in payload


def test_payload_validates_against_schema():
    payload = _fetch(FIXTURE)

    jsonschema.validate(payload, SCHEMA)
    for inst in payload["instances"]:
        jsonschema.validate(inst, SCHEMA["$defs"]["instance"])


def test_hourly_price_is_monthly_over_730_hours():
    for inst in _fetch(FIXTURE)["instances"]:
        assert inst["price_hourly"] == round(inst["price_monthly"] / 730, 4)
        assert abs(inst["price_hourly"] * 730 - inst["price_monthly"]) < 0.05


def test_monthly_base_price_is_used_not_the_yearly_one():
    def mutate(profile):
        profile["prices"][1]["amount"] = 1  # yearly option; must not matter
        profile["price"]["amount"] = 2000

    by_id = {i["id"]: i for i in _fetch(_profiles(mutate))["instances"]}

    assert by_id["pro"]["price_monthly"] == 20.0
    assert by_id["pro"]["price_hourly"] == 0.0274


def test_vcpu_is_threads_not_cores():
    fixture_pro = next(p for p in FIXTURE if p["slug"] == PRO)
    assert fixture_pro["cpu"] == {"cores": 3, "threads": 6}

    by_id = {i["id"]: i for i in _fetch(FIXTURE)["instances"]}
    assert by_id["pro"]["vcpu"] == 6
    # Essential reports 0 cores; only threads is usable
    assert by_id["essential"]["vcpu"] == 1


def test_instances_are_sorted_by_price_whatever_the_upstream_order():
    payload = _fetch(list(reversed(FIXTURE)))

    assert [i["id"] for i in payload["instances"]] == ["essential", "advanced", "pro"]


# --- MiB -> decimal GB ------------------------------------------------------

@pytest.mark.parametrize("mib, gb", [
    (1907, 2), (3815, 4), (5722, 6), (9537, 10), (14305, 15),
    (15259, 16), (28610, 30), (38147, 40), (47684, 50),
])
def test_mib_to_gb_recovers_the_decimal_plan_size(mib, gb):
    """Every ram/disk figure in the fixture; the tracked ones match prices/webdock.json."""
    assert webdock.mib_to_gb(mib, "test") == gb


@pytest.mark.parametrize("mib", [0, 1, 2048, 1905, 1909, 14400])
def test_mib_to_gb_rejects_sizes_that_are_not_whole_gb(mib):
    with pytest.raises(common.FetchError, match="not a whole number of GB"):
        webdock.mib_to_gb(mib, "test")


# --- scope / skip rules -----------------------------------------------------

def test_wordpress_profiles_are_excluded_by_slug_and_not_reported_unknown():
    fixture_slugs = {p["slug"] for p in FIXTURE}
    assert {"wp-starter-2026", "wp-business-2026", "wp-pro-2026"} <= fixture_slugs

    payload = _fetch(FIXTURE)

    assert len(FIXTURE) == 6 and len(payload["instances"]) == 3
    assert {i["name"] for i in payload["instances"]} == {"Essential", "Advanced", "Pro"}
    assert payload["unknown_plan_codes"] == []


def test_wordpress_flag_cannot_be_the_scope_rule():
    """The tracked Pro plan carries the same WordPress flag as the excluded WP plans."""
    flags = {p["slug"]: p["wordpressManagementIncluded"] for p in FIXTURE}

    assert flags[PRO] is True and flags["wp-pro-2026"] is True
    assert "pro" in {i["id"] for i in _fetch(FIXTURE)["instances"]}


def test_unmapped_profile_is_reported_not_published():
    new = copy.deepcopy(next(p for p in FIXTURE if p["slug"] == PRO))
    new["slug"] = "vps-epyc-max-2027"
    new["name"] = "Max"

    payload = _fetch(FIXTURE + [new])

    assert payload["unknown_plan_codes"] == ["vps-epyc-max-2027"]
    assert len(payload["instances"]) == 3
    assert "Max" not in {i["name"] for i in payload["instances"]}


def test_excluded_profile_is_never_parsed():
    def mutate(profile):
        profile.clear()
        profile["slug"] = "wp-pro-2026"

    assert len(_fetch(_profiles(mutate, slug="wp-pro-2026"))["instances"]) == 3


def test_profile_map_is_consistent_with_the_schema():
    props = SCHEMA["$defs"]["instance"]["properties"]
    tracked, excluded = PROFILE_MAP["profiles"], PROFILE_MAP["excluded"]

    assert not set(tracked) & set(excluded)
    ids = [spec["id"] for spec in tracked.values()]
    assert len(ids) == len(set(ids))
    for spec in tracked.values():
        assert set(spec) == {"id", "disk_type", "category", "bandwidth_tb"}
        assert spec["disk_type"] in props["disk_type"]["enum"]
        assert spec["category"] in props["category"]["enum"]
    for arch in webdock.PLATFORM_ARCHITECTURE.values():
        assert arch in props["architecture"]["enum"]


# --- failure paths ----------------------------------------------------------

def test_empty_response_raises():
    # what the API returns when locationId is dropped
    with pytest.raises(common.FetchError, match="no profiles for location 'dk'"):
        _fetch([])


@pytest.mark.parametrize("response", [
    {"id": 0, "message": "Invalid locationId"},
    None,
    "maintenance",
])
def test_non_list_response_raises(response):
    with pytest.raises(common.FetchError, match="expected a list"):
        _fetch(response)


def test_profile_without_slug_raises():
    with pytest.raises(common.FetchError, match=r"profile #4: missing key 'slug'"):
        _fetch(_profiles(lambda p: p.pop("slug")))


def test_non_object_profile_raises():
    with pytest.raises(common.FetchError, match=r"profile #6: missing key 'slug'"):
        _fetch(FIXTURE + ["vps-epyc-pro-2025"])


def test_duplicate_slug_raises():
    with pytest.raises(common.FetchError, match="'vps-epyc-pro-2025' is listed twice"):
        _fetch(FIXTURE + [copy.deepcopy(next(p for p in FIXTURE if p["slug"] == PRO))])


@pytest.mark.parametrize("key", ["name", "ram", "disk", "cpu", "price", "platform"])
def test_missing_profile_key_raises(key):
    with pytest.raises(common.FetchError, match=rf"profile 'vps-epyc-pro-2025': missing key '{key}'"):
        _fetch(_profiles(lambda p: p.pop(key)))


@pytest.mark.parametrize("key", ["amount", "unit", "currency", "billingPeriod"])
def test_missing_price_key_raises(key):
    with pytest.raises(common.FetchError, match=rf"'vps-epyc-pro-2025' price: missing key '{key}'"):
        _fetch(_profiles(lambda p: p["price"].pop(key)))


def test_missing_threads_raises():
    with pytest.raises(common.FetchError, match="'vps-epyc-pro-2025' cpu: missing key 'threads'"):
        _fetch(_profiles(lambda p: p["cpu"].pop("threads")))


@pytest.mark.parametrize("field, value, message", [
    ("currency", "USD", "currency is 'USD', expected 'EUR'"),
    ("currency", "DKK", "currency is 'DKK', expected 'EUR'"),
    ("unit", "ore", "unit is 'ore', expected 'cent'"),
    ("billingPeriod", "year", "billingPeriod is 'year', expected 'month'"),
    ("billingPeriod", None, "'billingPeriod' is None, expected str"),
    ("amount", "1960", "'amount' is '1960', expected int"),
    ("amount", 19.6, "'amount' is 19.6, expected int"),
    ("amount", True, "'amount' is True, expected int"),
    ("amount", None, "'amount' is None, expected int"),
    ("amount", 0, "amount is 0, expected a positive number of cents"),
    ("amount", -1960, "amount is -1960, expected a positive number of cents"),
])
def test_unusable_price_raises(field, value, message):
    with pytest.raises(common.FetchError, match=message):
        _fetch(_profiles(lambda p: p["price"].__setitem__(field, value)))


@pytest.mark.parametrize("threads, message", [
    (0, "threads is 0, expected at least 1"),
    ("6", "'threads' is '6', expected int"),
    (None, "'threads' is None, expected int"),
])
def test_unusable_thread_count_raises(threads, message):
    with pytest.raises(common.FetchError, match=message):
        _fetch(_profiles(lambda p: p["cpu"].__setitem__("threads", threads)))


@pytest.mark.parametrize("key, value, message", [
    ("ram", 9000, "'vps-epyc-pro-2025' ram: 9000 MiB is not a whole number of GB"),
    ("disk", 40960, "'vps-epyc-pro-2025' disk: 40960 MiB is not a whole number of GB"),
    ("ram", "9537", "'ram' is '9537', expected int"),
    ("disk", None, "'disk' is None, expected int"),
    ("name", None, "'name' is None, expected str"),
])
def test_unusable_spec_raises(key, value, message):
    with pytest.raises(common.FetchError, match=message):
        _fetch(_profiles(lambda p: p.__setitem__(key, value)))


@pytest.mark.parametrize("platform", ["ryzen_vps", "arm_vps", ""])
def test_unknown_platform_raises(platform):
    with pytest.raises(common.FetchError, match=f"unknown platform '{platform}'"):
        _fetch(_profiles(lambda p: p.__setitem__("platform", platform)))


def test_null_platform_raises():
    # the API documents platform as nullable
    with pytest.raises(common.FetchError, match="'platform' is None, expected str"):
        _fetch(_profiles(lambda p: p.__setitem__("platform", None)))


def test_a_broken_tracked_profile_fails_the_fetch_instead_of_being_dropped():
    with pytest.raises(common.FetchError):
        _fetch(_profiles(lambda p: p["price"].__setitem__("amount", None), slug=ESSENTIAL))


def test_one_retired_plan_still_publishes_the_rest():
    payload = _fetch([p for p in FIXTURE if p["slug"] != ADVANCED])

    assert [i["id"] for i in payload["instances"]] == ["essential", "pro"]


def test_floor_check_raises_when_the_tracked_plans_vanish():
    """Slug rotation (-2025 -> -2027): everything lands in unknown, nothing is published."""
    rotated = copy.deepcopy(FIXTURE)
    for profile in rotated:
        profile["slug"] = profile["slug"].replace("-2025", "-2027")

    with pytest.raises(common.FetchError) as exc:
        _fetch(rotated)

    message = str(exc.value)
    assert "only 0 of the tracked VPS profiles found (minimum 2)" in message
    assert "vps-epyc-pro-2027" in message


def test_floor_check_raises_with_a_single_tracked_plan_left():
    only_wp_and_pro = [p for p in FIXTURE if p["slug"] not in (ESSENTIAL, ADVANCED)]

    with pytest.raises(common.FetchError, match="only 1 of the tracked VPS profiles found"):
        _fetch(only_wp_and_pro)


def test_upstream_http_failure_propagates():
    def failing(url, *args, **kwargs):
        raise common.FetchError(f"GET {url} failed: HTTP Error 400: Bad Request")

    with pytest.raises(common.FetchError, match="HTTP Error 400"):
        webdock.fetch(common.Context(prices_dir=Path("prices"), http_get_json=failing))
