#!/usr/bin/env python3
"""Refresh ``certified_kubernetes`` in providers.json from CNCF's conformance repo.

    git clone --filter=blob:none --no-checkout https://github.com/cncf/k8s-conformance.git DIR
    python scripts/update_k8s_conformance.py --repo DIR [--dry-run]

A certified product is a folder ``v<minor>/<submission>/PRODUCT.yaml`` in that
repository. For every provider in SUBMISSIONS the newest such folder is
recorded, with the date it was merged. Only tree and commit data is read, so a
blobless clone is enough.
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from pathlib import Path

PROVIDERS_FILE = Path(__file__).parent.parent / "providers.json"
SOURCE_URL = "https://github.com/cncf/k8s-conformance/tree/master/{folder}"

#: Provider slug -> folder name of its managed Kubernetes offer in
#: cncf/k8s-conformance. Matched by hand against vendor and product name in
#: PRODUCT.yaml, because folder names mislead: "ske" is Samsung's, not
#: STACKIT's, and "t-systems-osc" is not T Cloud Public. A provider missing
#: here had no submission of its own for v1.30 to v1.37 (2026-12-17).
SUBMISSIONS = {
    "aws": "eks",
    "azure": "aks",
    "civo": "civo",
    "cyso": "cyso",
    "elastx": "elastx",
    "exoscale": "exoscale",
    "gcore": "gcore",
    "gcp": "gke",
    "hikube": "hikube",
    "ionos": "ionos-cloud",
    "metalstack": "metalstackcloud",
    "nebius": "nebius",
    "nws": "nws",
    "ovh": "ovh",
    "plusserver": "plusserver-pske",
    "scaleway": "scaleway",
    "stackit": "stackit-kubernetes-engine",
    "syseleven": "metakube-openstack",
    "upcloud": "upcloud",
}

_PRODUCT_RE = re.compile(r"v(\d+)\.(\d+)/([^/]+)/PRODUCT\.yaml")


class ConformanceError(Exception):
    """Raised when the conformance repository does not look as expected."""


def _git(repo: Path, *args: str) -> str:
    proc = subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True)
    if proc.returncode != 0:
        raise ConformanceError(f"git {args[0]} failed: {proc.stderr.strip()}")
    return proc.stdout


def newest_versions(repo: Path) -> dict[str, tuple[int, int]]:
    """Submission folder name -> newest Kubernetes version it is certified for."""
    newest: dict[str, tuple[int, int]] = {}
    # -z: without it git quotes paths containing spaces or non-ASCII characters.
    for path in _git(repo, "ls-tree", "-r", "-z", "--name-only", "HEAD").split("\0"):
        match = _PRODUCT_RE.fullmatch(path)
        if match:
            version = (int(match[1]), int(match[2]))
            newest[match[3]] = max(version, newest.get(match[3], version))
    return newest


def merged_on(repo: Path, folder: str) -> str:
    """Date the submission in ``folder`` reached the main branch."""
    dates = _git(
        repo, "log", "--first-parent", "--diff-filter=A", "--format=%cs", "HEAD", "--", f"{folder}/PRODUCT.yaml"
    ).split()
    if not dates:
        raise ConformanceError(f"no commit adds {folder}/PRODUCT.yaml; is the clone shallow?")
    return dates[-1]


def certifications(repo: Path) -> dict[str, dict[str, str]]:
    newest = newest_versions(repo)
    missing = sorted(f"{slug} ({name})" for slug, name in SUBMISSIONS.items() if name not in newest)
    if missing:
        raise ConformanceError(f"no submission found for: {', '.join(missing)}; folder renamed?")

    result = {}
    for slug, name in SUBMISSIONS.items():
        version = "{}.{}".format(*newest[name])
        folder = f"v{version}/{name}"
        result[slug] = {
            "version": version,
            "certified_at": merged_on(repo, folder),
            "source_url": SOURCE_URL.format(folder=folder),
        }
    return result


def apply(providers: dict, certified: dict[str, dict[str, str]]) -> list[str]:
    """Set the field in ``providers`` and describe each change."""
    changes = []
    for slug, entry in certified.items():
        if slug not in providers:
            raise ConformanceError(f"{slug} is not in providers.json")
        before = providers[slug].get("certified_kubernetes")
        if before != entry:
            old = before["version"] if before else "none"
            changes.append(f"{slug}: {old} -> {entry['version']} (certified {entry['certified_at']})")
            providers[slug]["certified_kubernetes"] = entry
    return changes


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--repo", required=True, type=Path, help="full-history clone of cncf/k8s-conformance")
    parser.add_argument("--providers-file", type=Path, default=PROVIDERS_FILE)
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args(argv)

    providers = json.loads(args.providers_file.read_text(encoding="utf-8"))
    try:
        changes = apply(providers, certifications(args.repo))
    except ConformanceError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1

    if changes and not args.dry_run:
        args.providers_file.write_text(
            json.dumps(providers, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print("\n".join(f"- {change}" for change in changes) or "No changes.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
