import json
from pathlib import Path

import jsonschema
import pytest

ROOT = Path(__file__).parent.parent
PLATFORMS = json.loads((ROOT / "platforms.json").read_text())
PROVIDERS = json.loads((ROOT / "providers.json").read_text())
SCHEMA = json.loads((ROOT / "platforms.schema.json").read_text())


def test_file_validates():
    jsonschema.validate(PLATFORMS, SCHEMA)


@pytest.mark.parametrize("slug", PLATFORMS)
def test_runs_on_listed_providers_and_is_not_one(slug):
    assert set(PLATFORMS[slug]["runs_on"]) <= set(PROVIDERS)
    assert slug not in PROVIDERS
    assert not (ROOT / "prices" / f"{slug}.json").exists()


@pytest.mark.parametrize("slug", [s for s in PLATFORMS if "fee_samples" in PLATFORMS[s]])
def test_derived_formula_reproduces_the_published_samples(slug):
    plan = PLATFORMS[slug]["plans"][0]
    for s in PLATFORMS[slug]["fee_samples"]:
        fee = plan["base_monthly"] + s["infra_monthly"] * plan.get("infra_percent", 0) / 100
        assert fee == pytest.approx(s["fee_monthly"], abs=0.011)
