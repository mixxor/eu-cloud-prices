# Contributing

This repo is a dataset, not an app. Almost every PR either **adds a provider**,
**corrects a number**, or **changes the tooling that fetches numbers**. The data
feeds [eucloudcost.com](https://www.eucloudcost.com), so a wrong figure becomes a
wrong comparison on a public site — every data change is reviewed and merged by a
human, including the ones a bot opens.

Contributions are welcome. The rules below are not style preferences; each one
comes from something that actually went wrong or got discussed in a past PR.

## Quick reference

| You want to | Touch | Don't touch |
|---|---|---|
| Add a provider | `prices/<slug>.json`, `providers.json`, README table | `normalized.json` |
| Fix / update prices | `prices/<slug>.json` | `normalized.json` |
| Fix provider metadata (certs, locations, links, IOPS) | `providers.json` | `prices/*.json` |
| Add or fix a Kubernetes platform (fee only) | `platforms.json` | `providers.json`, `prices/*.json` |
| Fix an automated provider's data | `scripts/fetchers/<slug>.py` + tests | `prices/<slug>.json` |
| Change tooling | `scripts/**`, `tests/**` | committed data files |

Automated providers (rewritten every Friday by `.github/workflows/fetch-prices.yml`):
**`aws`, `azure`, `gcp`, `ovh`, `scaleway`, `stackit`, `atlanticcloud`, `tcloud`,
`exoscale`, `nws`, `webdock`, `verda`, `metalstack`, `cleura`, `netcup`, `contabo`,
`ionos`** — the keys of `REGISTRY` in `scripts/fetchers/__init__.py`. Hand-editing
`instances` or `gpu_instances` in those files is pointless — the next run overwrites
you. The other blocks of those files, and every other provider, are maintained by
hand and automation never writes to them.

## Ground rules

**1. Every price is EUR, and every price has a public source.**
If the provider publishes in EUR, use the EUR figure they display. If the source is
another currency, convert with the ECB daily reference rate and record it in the
file's `fx` block (`base`, `rate_date`, `rates`, `source`). No hardcoded or
remembered rates — a guessed rate silently misprices everything downstream with no
trace. The source must be a public, linkable price list or API; put it in
`source_url` and in the PR body. Login-only, quote-only, or negotiated pricing does
not belong here.

**2. Never guess a number. Leave the key out instead.**
This is the single most common review finding. In #25 the contributor could not find
public volume IOPS figures, omitted `storage_iops`, and said so in `notes` — that is
exactly right. In #24 vCPU/RAM were *inferred* from SKU names; 94 vCPU and 47 RAM
values came out wrong, and because the site hard-filters clusters on vcpu/ram, 12
configurations rendered a VM that physically could not run the cluster it was priced
for. A missing field is visible. A plausible wrong field is not.

**3. `normalized.json` is generated. Never hand-edit it.**
`.github/workflows/normalize.yml` regenerates it from `prices/**` on every push to
`main`. Including it in a PR adds tens of thousands of noise lines and guarantees a
conflict with the next merge.

**4. One provider per PR.**
Bulk refreshes across many providers (#16, #20) are maintainer housekeeping. A
contributor PR that changes six providers at once cannot be partially merged when one
of the six has a bad figure.

**5. A month is 730 hours. Everywhere.**
`price_monthly` and `price_hourly` must be consistent under that constant even if the
provider bills on 720. One file previously used 720 and looked ~1.4 % cheaper than
every competitor in every comparison.

**6. Round like the rest of the dataset: 2–4 decimal places.**
`919.2628333333334` is a review comment waiting to happen.

**7. Billing-term variants are not new providers.**
Reservations, savings plans, RIs, CUDs (#24) belong on the instance as a price
variant with the commitment explained on the provider — not as `azure-reservations-1year`
pseudo-providers, which would put junk rows in every table and every compare page.
That needs frontend work first. Open an issue; don't model around it.

## Which providers are listed

Scope: European cloud providers, primarily VPS/VM and managed Kubernetes. AWS, Azure
and GCP are carried as reference points, not as an invitation to add more hyperscalers.

Within that scope a provider is listed when all four points below hold. Check them
before you build a price file. If you are unsure, open an issue first; it costs you
five minutes instead of an afternoon.

**1. It runs its own compute.**
The provider owns or leases the hardware and operates it, in its own data centre or in
colocation. Capacity rented from another provider is not listed a second time: no VMs
on rented dedicated servers, no resold cloud instances, no managed Kubernetes on top of
someone else's cloud. The upstream is what gets compared, and it is usually already
here. #105 was declined for this (VMs on servers rented from two listed providers).
Managed Kubernetes on a listed provider goes into
[`platforms.json`](#kubernetes-platforms) instead.

**2. It sells general-purpose servers.**
Root access to a VM or bare-metal machine with a public IPv4 address of its own,
included or orderable at a published price. If the address costs extra, record the fee
in `primary_ip`. A port range on a shared address, container-only plans and
application hosting (game panels, managed WordPress) cannot be compared with the rows
around them and are out of scope.

**3. Prices and traffic terms are public, and ordering is self-service.**
Ground rule 1 covers prices. Traffic is held to the same standard: the included volume
and the overage price, or an explicit unlimited or fair-use statement, must be
published, because every ranking on the site shows it. Ground rule 2 still applies to
everything else (IOPS, load balancer, block storage): leave out what is not published.
Offers that need a sales call or a quote do not belong here.

**4. An incorporated company stands behind it.**
A legal entity separate from its owner (GmbH, UG, B.V., S.r.l., Ltd. and the like) with
a public legal notice and a company registration number. Sole proprietorships are not
listed. The site sends people there to run production workloads and spend money.

Listing your own company is welcome and has happened before (#25). Say so in the PR
body. It changes nothing about the criteria or the review.

Meeting all four is necessary, not a guarantee. A provider whose figures cannot be
re-derived from its own public pages is held until they can.

The same four points apply after listing. A provider that stops meeting them, takes
its prices offline or can no longer be ordered is removed, with the reason in the PR.

## Adding a new provider

First check [Which providers are listed](#which-providers-are-listed).

1. `prices/<slug>.json` — slug is lowercase, no spaces, and **must equal the
   `provider` field inside the file** (the validator enforces this).
2. `providers.json` — one entry keyed by the same slug.
3. `README.md` — one row in the provider table.
4. Leave `normalized.json` alone.

Minimum viable price file:

```json
{
  "provider": "example",
  "fetched_at": "2026-08-21T10:00:00Z",
  "source": "Public price list",
  "source_url": "https://example.com/pricing",
  "manual": true,
  "control_plane_cost": 0,
  "instances": [
    {
      "id": "vps-2-8",
      "name": "VPS 2-8",
      "vcpu": 2,
      "ram_gb": 8,
      "disk_gb": 80,
      "disk_type": "nvme",
      "price_hourly": 0.017,
      "price_monthly": 12.49,
      "currency": "EUR",
      "architecture": "x86",
      "location": "eu",
      "category": "standard"
    }
  ],
  "load_balancer": { "price_monthly": 5.39 },
  "block_storage": { "price_per_gb_monthly": 0.044 },
  "egress": { "free_tb": 20, "price_per_gb_overage": 0.01 },
  "notes": "Volume IOPS not published; storage_iops omitted."
}
```

- Required top level: `provider`, `fetched_at`, `manual`, `instances`.
  Required per instance: `id`, `name`, `vcpu`, `ram_gb`, `disk_gb`, `price_monthly`, `currency`.
- `manual: true` for anything hand-collected. `false` only for files a fetcher writes.
- `fetched_at` is ISO 8601 and means *when you read the price*, not when you edited the file.
- `disk_type`, `category`, `architecture` and `currency` are closed enums — see
  [`prices/schema.json`](prices/schema.json). Need a value that isn't there? Say so in
  the PR; widening an enum is a deliberate decision, not a drive-by edit.
- `control_plane_cost`: `0` = free managed K8s, a number = monthly cost, `null` = no managed K8s.
- `control_plane_nodes` (optional): for managed K8s that bills the control-plane nodes as
  normal instances on top of `control_plane_cost`. `count` = nodes per cluster, `flavor` =
  the `name` of the instance they run on. If the provider does not publish the flavor, use
  the smallest one and set `"flavor_published": false`; the site then shows the cluster
  price as a lower bound.
- `offer` (optional, per instance): how the plan is sold. Leave it out when the plan can be
  bought both as a standalone server and as a managed-K8s worker node, which is the case
  for most providers.
  - `"k8s-node"`: only sold as a worker node inside the provider's managed Kubernetes.
    The server comparison (`/cloud-costs/`) skips it; the K8s calculator uses it.
  - `"vm"`: only sold as a standalone server, never as a managed-K8s node (a separate VPS
    or IaaS line next to the K8s offer). The managed-K8s calculator skips it; the server
    comparison and self-managed clusters use it.

  A provider whose node and server prices differ lists both, each with its `offer`.
- `id` should be the provider's own SKU identifier where one exists, so a price can be
  traced back to the source line item.
- 2-space indent, one blank-line-free trailing newline, keys in the order above.

### providers.json entry

```json
"example": {
  "name": "Example Cloud",
  "country": "NL",
  "flag": "/flags/nl.svg",
  "type": "managed",
  "managed_k8s": true,
  "control_plane_cost": 0,
  "locations": ["Amsterdam", "Rotterdam"],
  "certifications": ["ISO27001"],
  "egress_free_tb": 20,
  "website": "https://example.com/managed-kubernetes",
  "gpu_available": false,
  "storage_iops": {
    "max_iops": 7500,
    "max_bandwidth_mbps": 300,
    "source_type": "official",
    "source_url": "https://example.com/docs/volumes"
  }
}
```

Field rules that have actually come up in review:

- **`certifications`** — audited compliance attestations *about the organisation*
  only: `ISO27001`, `C5`, `PCI-DSS`, `FINMA`, `Swiss Hosting`, and similar. Not partner
  programmes (KCSP was rejected in #25), not CNCF Kubernetes conformance — conformance
  is a property of the K8s offering and is version-specific, so it has its own field.
  Keeping this column comparable across 33 providers is the whole point.
- **`certified_kubernetes`** — generated from `cncf/k8s-conformance`, never hand-edited.
  To add a provider, map its slug to its submission folder in `SUBMISSIONS` in
  `scripts/update_k8s_conformance.py` and run the script. The submission must be for the
  provider's own offer, not for the distribution it is built on.
- **`website`** — deeplink to the actual offer being priced (the managed-K8s or cloud
  product page), not the corporate root. #23 and #25 were both held for this.
- **`locations`** — either the provider's region codes (`fsn1`, `fr-par-1`) or city
  names, consistently within one provider.
- **`storage_iops`** — only with a `source_url`. Omit the whole block if the numbers
  are not published.
- **`type`** — `vm-only` or `managed`; must agree with `managed_k8s`.

## Kubernetes platforms

Some companies manage Kubernetes on another provider's servers. They are not providers
here: they get no price file, no `providers.json` entry and no provider page. `platforms.json`
holds only what they charge on top, and the server prices come from the provider's own file.
The site ranks them only in the Kubernetes calculator, as servers plus fee, with the first
plan that has `ha: true`.

A platform is listed when all four points hold:

1. It runs on a provider in `providers.json`, and the servers stay in the customer's own
   account there. Resold servers are out.
2. Its fee can be calculated from public figures: a price list, or a public calculator
   whose results the formula reproduces (at least three results in `fee_samples`; the
   tests check them). Quote-only plans are left out.
3. An incorporated company stands behind it, as for providers.
4. `self_service` says whether it can be ordered without a call. `false` is allowed and
   is shown on the site.

`control_plane` decides which servers the customer pays for: `platform` means the fee
covers the control plane, `customer` means it runs on extra servers in the customer's account.
`ha` is set per plan: `true` for a replicated control plane, `false` for a single zone or a
single server, so a development plan is not compared with a production setup.

The file is maintained by hand and validated against `platforms.schema.json`.

## Updating prices for an existing provider

Same file, and please also bump `fetched_at`. In the PR body: the source URL, and
which instances moved. If a plan disappeared upstream, remove it and say so — silent
deletions look like data loss to the plausibility gate and to reviewers.

Whole-instance renames matter: the site keys on `id`, so changing an `id` is a delete
plus an add, not an edit.

## Fetcher and tooling changes

`scripts/fetchers/<slug>.py` + a registration in `scripts/fetchers/__init__.py`, and:

- **Tests are not optional.** Every fetcher has one under `tests/`, driven by a
  recorded response in `tests/fixtures/`. No live network calls in tests.
- **No silent fallbacks.** `fx.py` raises rather than substituting a rate; a fetcher
  should skip a provider rather than publish a number it isn't sure about. Unknown
  upstream plan codes go into `unknown_plan_codes` for review — not dropped, not guessed
  (see the OVH flavor map in `scripts/fetchers/data/ovh_flavors.json`).
- **Specs come from an authoritative source or the SKU is not published.** Joining
  against an already-verified spec table beats regex-inferring vCPU/RAM from a name.
- New fetchers need an entry in the README's "Automated updates" section, and only
  belong there if the provider has a public, unauthenticated pricing endpoint.

The weekly workflow gates fetched files with `scripts/plausibility_check.py` before
opening a PR: an instance count drop >20 %, a >1.5x price jump, a <0.5x price drop, a
zero/negative/missing price, or a currency change is a **hard** failure and the PR opens
as a `blocked` draft. Median moves >25 %, spec drift and id churn are **soft** flags.
If you change thresholds or add an entry to `OVERRIDES`, justify it in the PR — that
gate is the last thing standing between an upstream API change and a wrong public price.

## Local checks

```bash
pip install -r requirements-dev.txt

python -m pytest tests/ -v                      # what CI runs first
python scripts/validate-prices.py               # schema + provider/filename match
python scripts/validate-prices.py prices/example.json   # just yours
node scripts/normalize.js /tmp/normalized.json  # confirm your file merges cleanly

python scripts/fetch_prices.py --provider all --dry-run   # fetcher work only
python scripts/plausibility_check.py --provider aws
```

CI (`validate-prices.yml`) runs pytest, the schema validator and a JSON syntax check on
every PR touching `prices/**`, `scripts/**`, `tests/**`, `requirements-dev.txt` or
`pytest.ini`. Green CI is necessary, not sufficient — the schema cannot tell whether
12.49 is the right price.

## Branches, commits, PRs

- Branch off `main`: `feat/add-provider-example`, `fix/ionos-pricing`,
  `chore/refresh-netcup`. `bot/prices-*` is reserved for automation.
- [Conventional Commits](https://www.conventionalcommits.org/) in commit and PR titles:
  `feat: add ScaleUp as a new provider`, `fix(ionos): pricing is calculated per core`,
  `chore(hetzner): add ccx price updates`.
- A good PR body — #25 is the model — says: what changed, the source URL and how the
  figures were read from it, anything deliberately left out and why, and that
  `normalized.json` was left to CI.

## What review looks like

Expect the numbers to be re-derived from the source, not just read. #24 was re-fetched
three weeks later and re-implemented from scratch before an answer came back. Expect
questions about the fields above, and expect a request to drop a value rather than
approximate it.

Pushback is welcome and has changed outcomes — bring the source. Data corrections that
land are announced back on the PR once they are live on the site.

## Reporting instead of fixing

Open an issue when: pricing has moved but you cannot verify every tier; a provider
should be added but you have no time to build the file; you are not sure a provider
meets the listing criteria; the data model needs a new
field (billing-term variants, a new enum value). Model changes
get designed before they get merged.

## Data caveat

Everything here is public information, provided as-is for comparison. Prices change
without notice; verify with the provider before spending money on the strength of it.
