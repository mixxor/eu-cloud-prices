"""certified_kubernetes: read from a (local, throwaway) clone of cncf/k8s-conformance."""
import json
import os
import re
import subprocess
from datetime import date
from pathlib import Path

import pytest

from scripts import update_k8s_conformance as conformance

PROVIDERS = json.loads((Path(__file__).parent.parent / "providers.json").read_text(encoding="utf-8"))


def commit(repo: Path, day: str, *paths: str) -> None:
    for path in paths:
        (repo / path).parent.mkdir(parents=True, exist_ok=True)
        (repo / path).write_text(f"{path} {day}\n")
    env = {**os.environ, "GIT_AUTHOR_DATE": f"{day}T12:00:00Z", "GIT_COMMITTER_DATE": f"{day}T12:00:00Z"}
    git = ["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@example.com", "-c", "commit.gpgsign=false"]
    subprocess.run([*git, "add", "-A"], check=True, env=env)
    subprocess.run([*git, "commit", "-q", "--no-verify", "-m", day], check=True, env=env)


@pytest.fixture
def repo(tmp_path, monkeypatch) -> Path:
    path = tmp_path / "k8s-conformance"
    path.mkdir()
    subprocess.run(["git", "init", "-q", str(path)], check=True)
    monkeypatch.setattr(conformance, "SUBMISSIONS", {"ovh": "ovh", "stackit": "stackit-kubernetes-engine"})
    commit(path, "2026-01-10", "v1.9/ovh/PRODUCT.yaml", "v1.34/stackit-kubernetes-engine/PRODUCT.yaml")
    commit(path, "2026-04-15", "v1.35/ovh/PRODUCT.yaml", "v1.36/ske/PRODUCT.yaml", "v1.36/ovh/README.md")
    return path


def test_newest_version_is_compared_as_numbers_and_needs_a_product_file(repo):
    assert conformance.certifications(repo) == {
        "ovh": {"version": "1.35", "certified_at": "2026-04-15",
                "source_url": "https://github.com/cncf/k8s-conformance/tree/master/v1.35/ovh"},
        "stackit": {"version": "1.34", "certified_at": "2026-01-10",
                    "source_url": "https://github.com/cncf/k8s-conformance/tree/master/v1.34/stackit-kubernetes-engine"},
    }


def test_a_later_edit_does_not_move_the_certification_date(repo):
    commit(repo, "2026-09-01", "v1.35/ovh/PRODUCT.yaml")
    assert conformance.certifications(repo)["ovh"]["certified_at"] == "2026-04-15"


def test_main_updates_only_the_field_and_is_idempotent(repo, tmp_path, capsys):
    target = tmp_path / "providers.json"
    target.write_text(json.dumps({"ovh": {"name": "OVHcloud"}, "stackit": {"name": "STACKIT"}, "x": {"name": "Zürich"}}))
    args = ["--repo", str(repo), "--providers-file", str(target)]

    assert conformance.main([*args, "--dry-run"]) == 0
    assert "certified_kubernetes" not in target.read_text()

    assert conformance.main(args) == 0
    written = json.loads(target.read_text(encoding="utf-8"))
    assert written["ovh"]["name"] == "OVHcloud" and written["x"] == {"name": "Zürich"}
    assert written["ovh"]["certified_kubernetes"]["version"] == "1.35"
    assert "- ovh: none -> 1.35 (certified 2026-04-15)" in capsys.readouterr().out

    assert conformance.main(args) == 0
    assert capsys.readouterr().out == "No changes.\n"


def test_a_vanished_submission_fails_and_writes_nothing(repo, tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(conformance, "SUBMISSIONS", {"ovh": "ovh", "civo": "civo"})
    target = tmp_path / "providers.json"
    target.write_text('{"ovh": {}, "civo": {}}')
    assert conformance.main(["--repo", str(repo), "--providers-file", str(target)]) == 1
    assert "civo (civo)" in capsys.readouterr().err
    assert target.read_text() == '{"ovh": {}, "civo": {}}'


def test_providers_json_carries_the_field_exactly_for_the_mapped_managed_offers():
    carrying = {slug for slug, entry in PROVIDERS.items() if "certified_kubernetes" in entry}
    assert carrying == set(conformance.SUBMISSIONS)
    for slug in carrying:
        assert PROVIDERS[slug]["managed_k8s"] is True
        entry = PROVIDERS[slug]["certified_kubernetes"]
        assert set(entry) == {"version", "certified_at", "source_url"}
        assert re.fullmatch(r"\d+\.\d+", entry["version"])
        date.fromisoformat(entry["certified_at"])
        folder = f"v{entry['version']}/{conformance.SUBMISSIONS[slug]}"
        assert entry["source_url"] == conformance.SOURCE_URL.format(folder=folder)
