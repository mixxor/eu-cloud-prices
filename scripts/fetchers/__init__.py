"""Provider price fetchers.

Each provider module exposes ``fetch(ctx) -> dict`` returning a payload that
conforms to ``prices/schema.json``.
"""

from . import (
    atlanticcloud,
    aws,
    azure,
    cleura,
    contabo,
    exoscale,
    gcp,
    ionos,
    metalstack,
    netcup,
    nws,
    ovh,
    scaleway,
    stackit,
    tcloud,
    verda,
    webdock,
)

REGISTRY = {
    "atlanticcloud": atlanticcloud.fetch,
    "aws": aws.fetch,
    "azure": azure.fetch,
    "cleura": cleura.fetch,
    "contabo": contabo.fetch,
    "exoscale": exoscale.fetch,
    "gcp": gcp.fetch,
    "ionos": ionos.fetch,
    "metalstack": metalstack.fetch,
    "netcup": netcup.fetch,
    "nws": nws.fetch,
    "ovh": ovh.fetch,
    "scaleway": scaleway.fetch,
    "stackit": stackit.fetch,
    "tcloud": tcloud.fetch,
    "verda": verda.fetch,
    "webdock": webdock.fetch,
}
