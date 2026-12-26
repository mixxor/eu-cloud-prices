# EU Cloud Prices

Open dataset of European cloud provider pricing for VPS instances, Kubernetes, and related services.

Data source for [eucloudcost.com](https://www.eucloudcost.com)

## Providers

| Provider | Type | Country |
|----------|------|---------|
| Hetzner | VM + Managed K8s | DE |
| OVH | VM + Managed K8s | FR |
| Scaleway | VM + Managed K8s | FR |
| IONOS | VM + Managed K8s | DE |
| UpCloud | VM + Managed K8s | FI |
| Exoscale | VM + Managed K8s | CH |
| STACKIT | VM + Managed K8s | DE |
| Civo | Managed K8s | UK |
| Infomaniak | VM + Managed K8s | CH |
| Hikube | VM + Managed K8s + GPU + DBaaS | CH |
| netcup | VM | DE |
| Contabo | VM | DE |
| Atlantic.Cloud | VM | PT |
| Euronodes | VM | CY |
| Hostinger | VM | LT |
| Aruba Cloud | VM | IT |
| Webdock | VM | DK |
| gridscale | VM | DE |
| Leafcloud | VM | NL |
| plusserver | VM | DE |
| Cyso | VM | NL |
| metalstack | VM | DE |
| T Cloud Public | VM + Managed K8s + GPU | DE |
| SysEleven | VM + Managed K8s + GPU | DE |
| enum | Managed K8s | DE |
| focusnet | Managed K8s | DE |
| Elastx | VM + Managed K8s + GPU | SE |
| Verda | VM + GPU | FI |
| AWS | VM + Managed K8s | US |
| Azure | VM + Managed K8s | US |
| GCP | VM + Managed K8s | US |

## Structure

```
├── prices/              # Individual provider pricing files
│   ├── hetzner.json
│   ├── aws.json
│   └── ...
├── normalized.json      # Combined data from all providers
├── providers.json       # Provider metadata (features, certifications, locations)
└── platforms.json       # Managed K8s platforms that run on a listed provider (fee only)
```

## Automated updates

Seventeen providers are refreshed automatically every Friday by
[`.github/workflows/fetch-prices.yml`](.github/workflows/fetch-prices.yml).
They are the providers with public, unauthenticated pricing data. Every other
provider file is maintained by hand and is never written to by automation.

| Source | Providers |
|---|---|
| Public pricing API | `aws`, `azure`, `ovh`, `scaleway`, `stackit`, `atlanticcloud`, `tcloud`, `exoscale`, `nws`, `webdock`, `verda`, `metalstack`, `cleura` |
| Data embedded in the provider's own price pages | `gcp`, `netcup`, `contabo` |
| Official price list published as Markdown | `ionos` |

A fetcher owns `instances` (and `gpu_instances` where the file has that list)
plus the bookkeeping keys (`fetched_at`, `source`, `source_url`, `manual`,
`unknown_plan_codes`). Everything else in a file — load balancer, storage,
egress, control plane, notes — stays hand-maintained and survives every run.

`gcp` reads Google's public pricing pages on cloud.google.com (general-purpose,
compute-optimized, memory-optimized). Those pages embed the tables for every
region in the HTML; the fetcher takes the europe-west1 on-demand hourly prices
and fails if it finds fewer than 100 machine types, so a page redesign shows up
as a failed-fetch issue rather than a shrunken file. The old JSON feed on
www.gstatic.com was withdrawn in Aug 2026 (#36).

The workflow fetches all providers in one pass, validates required fields, runs
the schema-validation tests against `prices/schema.json`, then runs
`scripts/plausibility_check.py` once for every provider (`--json-out` gives a
per-provider verdict alongside the human-readable report). It then opens **one
PR per provider that actually changed**, each on its own `bot/prices-<provider>`
branch:

- A provider whose file changed and passed the gate cleanly gets a normal PR,
  ready for review.
- A provider whose file changed but tripped a hard finding still gets a PR —
  as a **draft**, labelled `blocked`, with the warning and that provider's
  findings at the top of the body. The gate's job is to make the risk
  unmissable, not to hide the diff: reviewing a blocked PR is how you see
  exactly what changed and decide whether to mark it ready.
- A provider whose fetch itself failed (e.g. an upstream 404) never produces a
  diff, so it gets no PR; instead the workflow opens (or updates) one issue
  per failed provider. Timeouts, connection errors, 429 and 5xx responses are
  retried up to three times first; a 403 or 404 is not.
- A provider with no change at all gets nothing.

Re-running the workflow updates each provider's existing PR in place (body,
and a ready ⇄ draft transition if its verdict flipped) rather than opening a
duplicate. `normalized.json` is never touched by this workflow — pushing to
`main` under `prices/**` regenerates it separately via
[`.github/workflows/normalize.yml`](.github/workflows/normalize.yml), so five
per-provider PRs never fight over regenerating it themselves. A human reviews
and merges every data change.

Run it locally:

```bash
pip install -r requirements-dev.txt
python scripts/fetch_prices.py --provider all --dry-run
python scripts/plausibility_check.py                       # gate everything
python scripts/plausibility_check.py --provider aws        # gate one provider
python scripts/plausibility_check.py --json-out /tmp/verdicts.json
```

### Design decisions

Some choices in the fetchers look arbitrary until you know why they were made.

**Exchange rates have no fallback.** `scripts/fetchers/fx.py` fetches the ECB
daily reference rate and raises if it cannot. It never substitutes a default.
A guessed rate would silently misprice every USD-sourced instance with no trace
in the output, so `aws` and `gcp` are skipped on an ECB outage instead. The
providers that are EUR at source — `azure`, `ovh`, `scaleway`,
`atlanticcloud` — do not depend on the rate and keep updating regardless.

**The plausibility gate measures price movement net of FX.** A file records the
rate it was built with in its `fx` block, so a 50% swing caused purely by the
euro moving is not mistaken for a 50% price change. Only files carrying an `fx`
block are netted; the rest are compared directly.

**A month is 730 hours everywhere.** Hourly-to-monthly conversion uses the same
constant for every provider. One provider's file previously used 720, which
made it look ~1.4% cheaper than its competitors in any comparison. Consistency
matters more here than matching any single provider's own arithmetic.

**OVH's flavor specs are maintained by hand.**
`scripts/fetchers/data/ovh_flavors.json` supplies vCPU, RAM, disk and GPU
figures. OVH's catalog carries a technical sheet per flavor to copy them from,
but it is incomplete (it omits the NVMe data disks of the `i1` flavors), so
check a new entry against ovhcloud.com. `disk_gb` is the sum of all local disks,
except for `i1`, which counts only the data disks. Flavors absent from the map
are reported in the file's `unknown_plan_codes`, with three groups left out on
purpose: flavors OVH tags `legacy`, Windows flavors, and flavors listed at price
0 (announced, not yet priced; they are reported once a price appears). Adding a
tier means adding its specs to that map.

**OVH is one file from two catalogs.** Besides the Public Cloud flavors, the
fetcher reads OVH's VPS order catalog and adds the range OVH currently sells
(the plans tagged `website:show`) as instances with `category: "vps"`. Their
specs come from the catalog itself. The price is the monthly rate without
commitment, not the 12-month "from" price on ovhcloud.com, and there is no
hourly price because VPS are billed monthly. Older VPS generations still in
the catalog and local-zone plans are skipped. VPS are not Public Cloud
instances and cannot be Managed Kubernetes worker nodes, so anything that
prices an OVH cluster has to leave `category: "vps"` out.

**Some providers publish prices but not shapes.** `exoscale` publishes a
price per size name and nothing else; `cleura` and `ionos` publish unit rates
per vCPU and per GB of RAM; `metalstack` publishes physical cores where this
dataset records threads. For these the specs live in a hand-kept map under
`scripts/fetchers/data/` (`exoscale_flavors.json`, `cleura_flavors.json`,
`ionos_flavors.json`, `metalstack_flavors.json`, `webdock_profiles.json`) and
only the price comes from upstream — the same arrangement as OVH. An upstream
item with no map entry is listed in `unknown_plan_codes`, never guessed.
Adding a size means adding its specs to the map.

**Upstream's own monthly figure is ignored when it assumes 720 hours.** `nws`,
`cleura` and `metalstack` quote a month of 720 hours. Their fetchers take the
hourly rate and multiply by 730 like everyone else's.

**netcup prices include the IPv4 address.** The plan cards carry the net price
without IPv4; the product pages carry the net IPv4 option price. The fetcher
adds the two for every line that does not already include an IPv4 address
(vGPU does), because that is the configuration a customer gets by default.
It reads one product page per line and applies that line's IPv4 price to all
of its plans.

**contabo product ids are discovered on every run.** The catalog endpoints
take opaque CMS ids that can change, so the fetcher reads them from the two
VPS pages each time. A plan shown with a crossed-out previous price fails the
fetch instead of publishing a promotional price.

**GPU lists are gated too.** The plausibility gate checks `gpu_instances` with
the same rules as `instances`, and counts each list on its own so an emptied
GPU list cannot hide behind an intact regular one.

**Component checks.** Besides `instances`, the gate inspects
`control_plane_cost` and the `load_balancer`, `block_storage`,
`object_storage` and `egress` blocks. Every numeric price-like field is
checked (names containing `price`, `retrieval`, or ending in `_monthly`,
`_hourly`, `_cost`; nested `tiers` included). Notes, `currency`, bandwidth,
quotas, booleans and strings are skipped.

| Check | Severity | Rule |
|---|---|---|
| `component_negative_price` | hard | any price field below 0 |
| `component_price_missing` | hard | number at HEAD, now missing, null or non-numeric |
| `component_price_zeroed` | hard | positive at HEAD, now exactly 0 |
| `component_currency_change` | hard | a block's own `currency` differs from HEAD (prices then not compared) |
| `component_price_move` | soft | moved more than `COMPONENT_MOVE_PCT` (15 %, per-provider override via `OVERRIDES`) |
| `egress_free_allowance_change` | soft | any `free_*` field of `egress` changed, including number <-> `"unlimited"` |

Movement is measured net of FX exactly like instance prices: for files with a
USD rate on both sides the EUR figures are converted back to source currency
first. A block that carries its own `currency` is compared as-is.

**What the gate does not check.** For `aws` and `gcp` the component blocks are
derived from hardcoded source-currency constants that do not refresh. The gate
flags movement versus HEAD, so it cannot detect a constant that never changes
and has drifted from the provider's real price. Nor does it check that a
component exists at all (a provider that never had one is not flagged), tier
structure, or `object_storage` allowances such as `included_*`/`free_*`.

## Data Format

### prices/*.json

Each provider file contains:

```json
{
  "provider": "hetzner",
  "fetched_at": "2026-01-25T19:32:47.301Z",
  "instances": [
    {
      "id": "ccx13",
      "name": "CCX13",
      "vcpu": 2,
      "ram_gb": 8,
      "disk_gb": 80,
      "disk_type": "nvme",
      "price_hourly": 0.02,
      "price_monthly": 12.49,
      "currency": "EUR",
      "architecture": "x86",
      "location": "eu",
      "category": "dedicated"
    }
  ],
  "load_balancer": { "price_monthly": 5.39 },
  "block_storage": { "price_per_gb_monthly": 0.044 },
  "egress": { "free_tb": 20, "price_per_gb_overage": 0.01 }
}
```

### normalized.json

Combined data from all providers:

```json
{
  "last_updated": "2026-01-25T19:32:53.284Z",
  "providers": {
    "hetzner": { ... },
    "aws": { ... }
  },
  "errors": []
}
```

### providers.json

Provider metadata:

```json
{
  "hetzner": {
    "name": "Hetzner",
    "country": "DE",
    "flag": "de",
    "type": "managed",
    "managed_k8s": true,
    "control_plane_cost": 0,
    "locations": ["Falkenstein", "Nuremberg", "Helsinki"],
    "certifications": ["ISO27001"],
    "free_egress_tb": 20
  }
}
```

`certified_kubernetes` is set for managed Kubernetes offers with a submission in
[cncf/k8s-conformance](https://github.com/cncf/k8s-conformance): the newest certified
Kubernetes version, the date that submission was merged, and a link to it.

```json
"certified_kubernetes": {
  "version": "1.37",
  "certified_at": "2026-08-31",
  "source_url": "https://github.com/cncf/k8s-conformance/tree/master/v1.37/scaleway"
}
```

A missing field means no submission was found under the provider's own name; the offer may
still build on a certified distribution.
[`update-k8s-conformance.yml`](.github/workflows/update-k8s-conformance.yml) checks for
newer versions every Monday and opens a PR.

## Currency

All prices are in **EUR**.

## Contributing

Found outdated pricing? Open an issue or PR.

## License

This data is provided as-is for informational purposes. Pricing data is sourced from public APIs and provider websites. Always verify with the provider before making purchasing decisions.
